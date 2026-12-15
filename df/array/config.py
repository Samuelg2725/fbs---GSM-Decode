"""4-antenna array: blade roles A/B/C and saved set-up (~/field/array.json)."""
import json
import os

import core.common as C


# ------------------------------------------------------------------------------------------------- configuration
def config_path():
    return os.path.join(C.field_dir(), "array.json")



def load_config():
    try:
        with open(config_path()) as f:
            return json.load(f) or {}
    except (OSError, ValueError):
        return {}



def save_config(cfg):
    path = config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, path)



def pick_roles(args, cfg, plugged=None):
    """Serials of blades A, B, C: command line > ~/field/array.json > the dashboard's blade roles (decode -> A,
    the others in serial order -> B, C). Returns ({"A":..,"B":..,"C":..}, [notes])."""
    plugged = [b["serial"] for b in (C.list_blades() if plugged is None else plugged) if b.get("serial")]
    roles, notes = {}, []
    for k in "ABC":
        v = getattr(args, k.lower(), None) or cfg.get(k)
        if v:
            roles[k] = v
    if len(roles) < 3:
        dash = {}
        try:
            with open(os.path.join(C.field_dir(), "dash_settings.json")) as f:
                dash = (json.load(f) or {}).get("blades") or {}
        except (OSError, ValueError):
            pass
        if "A" not in roles:
            dec = [s for s, r in dash.items() if r == "decode" and s in plugged]
            if dec:
                roles["A"] = dec[0]
                notes.append("blade A = %s (the dashboard's decode blade)" % _short(dec[0]))
        rest = [s for s in sorted(plugged) if s not in roles.values()]
        for k in "ABC":
            if k not in roles and rest:
                roles[k] = rest.pop(0)
                notes.append("blade %s = %s (next plugged-in blade - set it with --%s to be sure)"
                             % (k, _short(roles[k]), k.lower()))
    for k, s in roles.items():
        if plugged and s not in plugged:
            notes.append("blade %s (%s) is NOT plugged in" % (k, _short(s)))
    return roles, notes



def _short(serial):
    return (serial or "?")[:8] + ("..." if serial and len(serial) > 8 else "")

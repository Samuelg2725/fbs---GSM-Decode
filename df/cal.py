"""Two-antenna zero offset (the dashboard's 'zero on target'), per frequency."""
import json

import core.common as C


def _apply_cal(args, key):
    """Use the zero offset saved for this frequency (the dashboard's "zero here" button writes --cal-file:
    {"lte:6400": {"cal_phase": rad, ...}, "wifi:2.4:6": {...}}). A --cal-phase given by hand is the fallback."""
    if not hasattr(args, "_cal_cli"):
        args._cal_cli = getattr(args, "cal_phase", 0.0)
    args.cal_phase = args._cal_cli
    path = getattr(args, "cal_file", None)
    if not path:
        return
    try:
        with open(path) as f:
            e = (json.load(f) or {}).get(key)
    except (OSError, ValueError):
        return
    if e and e.get("cal_phase") is not None:
        args.cal_phase = float(e["cal_phase"])
        C.info("zero offset for %s: %+.3f rad (set %s)" % (key, args.cal_phase, e.get("utc", "?")))

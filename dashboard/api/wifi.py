"""The Wi-Fi page: access points heard."""
import csv

from dashboard.api.base import fpath
from dashboard.logs.wifi import _wifi_attempts, _wifi_watch_attempts, _wifi_watch_log


# ------------------------------------------------------------------------------------------------------ wi-fi
def wifi_aps(n=400):
    out = {}
    try:
        with open(fpath("wifi_aps.csv")) as fh:
            for r in csv.DictReader(fh):
                if r.get("bssid"):
                    out[r["bssid"].lower()] = r
    except OSError:
        return []
    rows = list(out.values())[-n:]
    for r in rows:
        r["last"] = (r.get("last_seen_utc") or r.get("time_utc") or "")[11:19]
    return rows



def wifi_state(sup):
    st = {"aps": wifi_aps(), "attempts": {}, "target": sup.wifi_target, "df_mode": sup.df_mode}
    for k, fn in (("wifi", _wifi_attempts), ("wifi_watch", _wifi_watch_attempts),
                  ("wifi_watch_log", _wifi_watch_log)):
        try:
            t = fn(sup)
        except Exception:                                # noqa: BLE001
            t = None
        if t:
            st["attempts"][k] = t
    return st

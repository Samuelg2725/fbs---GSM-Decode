"""Pick the right 'attempts' table for whichever tool is running."""
from dashboard.logs.gsm import _gsm_attempts, _gsm_track_attempts, _gsm_track_log
from dashboard.logs.lte import _lte_attempts, _lte_track_attempts, _lte_track_log
from dashboard.logs.modems import _compare_attempts, _modem_timing_attempts
from dashboard.logs.nr import _nr_attempts, _nr_track_attempts, _nr_track_log
from dashboard.logs.wifi import _wifi_attempts, _wifi_watch_attempts, _wifi_watch_log


def _attempts(sup):
    """Per-frequency attempts table for each SDR scan/track that is running or recently ran."""
    out = {}
    for tool, fn in (("lte", _lte_attempts), ("nr", _nr_attempts), ("gsm", _gsm_attempts),
                     ("wifi", _wifi_attempts), ("lte_track", _lte_track_attempts), ("nr_track", _nr_track_attempts),
                     ("gsm_track", _gsm_track_attempts), ("wifi_watch", _wifi_watch_attempts)):
        t = fn(sup)
        if t:
            out[tool] = t
    for tool in ("compare", "compare_gsm", "compare_both", "sync"):
        t = _compare_attempts(sup, tool)
        if t:
            out[tool] = t
    t = _modem_timing_attempts(sup)
    if t:
        out["modem_timing"] = t
    for tool, fn in (("lte_track_log", _lte_track_log), ("gsm_track_log", _gsm_track_log),
                     ("wifi_watch_log", _wifi_watch_log), ("nr_track_log", _nr_track_log)):
        t = fn(sup)
        if t:
            out[tool] = t
    return out

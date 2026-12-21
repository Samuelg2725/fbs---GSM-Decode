"""The lists the dashboard keeps in files: the decode watch list and its status, the target list."""
import time

from dashboard.api.base import _read_json, fpath


# ----------------------------------------------------------------------------------------------- decode service
def read_watch():
    w = _read_json(fpath("decode_watch.json"), {})
    w.setdefault("entries", [])
    w.setdefault("settings", {})
    return w



def _wkey(e):
    return "%s:%s" % (e.get("tech"), e.get("chan")) + ("" if e.get("id") in (None, "") else ":%s" % e["id"])



def decode_status(raw=False):
    """The decode service's last status. Its rows are kept only for cells still on the decode list (the cell, or
    its whole channel): a cell you removed or cleared from Decode stops showing as "SDR decoded" straight away,
    even while the service is stopped and its status file still holds the old row."""
    s = _read_json(fpath("decode_status.json"), {})
    if s and s.get("running") and time.time() - s.get("t", 0) > 60:
        s["stale"] = True
    if s and not raw and s.get("rows"):
        watch = {_wkey(e) for e in read_watch()["entries"]}
        s["rows"] = [r for r in s["rows"] if r.get("key") in watch or
                     "%s:%s" % (r.get("tech"), r.get("chan")) in watch]
    return s



# ---------------------------------------------------------------------------------------------------- targets
_SAME = ("tech", "chan", "cid", "cell_id", "tac", "band")


def is_scan(t):
    """A band-only entry (network + band, nothing about a cell): the modems scan that band and the cells they find
    fill the Cells table - it is not one cell to look for, so it never pops up as "target found"."""
    return (t.get("band") is not None and t.get("chan") is None and t.get("cid") is None
            and t.get("cell_id") is None and t.get("tac") is None and not t.get("operator"))


def cell_band(tech, chan):
    """The band number a cell is in (4G 20, 5G 28, 2G 900 / 1800, 3G 1 / 8 ...), None if not known."""
    import modems.plan as MP
    if tech == "UMTS":
        from dashboard.api.channels import umts_band
        try:
            return int(umts_band(chan)[0])
        except (TypeError, ValueError, IndexError):
            return None
    return MP.target_band({"tech": tech, "chan": chan})


def _same_key(t):
    """What a target matches on: two targets with the same key are the same target."""
    return tuple(t.get(k) for k in _SAME) + ((t.get("operator") or "").lower(),)


def _dedupe(ts):
    """Keep the first of any targets that match the same cells (older lists may hold copies)."""
    seen, out = set(), []
    for t in ts:
        k = _same_key(t)
        if k in seen:
            continue
        seen.add(k)
        out.append(t)
    return out


def read_targets():
    return _dedupe(_read_json(fpath("targets.json"), {}).get("targets", []))



def match_targets(cell, targets):
    hits = []
    for t in targets:
        if is_scan(t):
            continue
        if t.get("tech") and t["tech"] != cell["tech"]:
            continue
        if t.get("band") is not None and t.get("chan") is None and cell_band(cell["tech"], cell["chan"]) != t["band"]:
            continue
        if t.get("chan") is not None and t["chan"] != cell["chan"]:
            continue
        if t.get("cid") is not None and t["cid"] != cell["id"]:
            continue
        if t.get("cell_id") is not None and str(t["cell_id"]) != str(cell.get("cell_id") or ""):
            continue
        if t.get("tac") is not None and str(t["tac"]) != str(cell.get("tac") or ""):
            continue
        if t.get("operator") and t["operator"].lower() not in (cell.get("operator") or "").lower():
            continue
        hits.append(t)
    return hits

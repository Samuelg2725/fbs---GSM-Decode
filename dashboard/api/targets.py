"""The target list (~/field/targets.json) and the one-line cell spec form."""
import re
import time

import core.common as C
import modems.plan as MP
from dashboard.api.base import AUTO, HEARD_NOW_S, TSEEN, _CELL_CACHE, _LOCK, _read_json, _write_json, fpath, settings
from dashboard.api.cells import cells_rows
from dashboard.api.channels import _mhz
from dashboard.api.decode import decode_action
from dashboard.api.lists import _same_key, cell_band, decode_status, is_scan, match_targets, read_targets


_ID = [0]



def _norm_target(t, source):
    def num(v):
        if v in (None, ""):
            return None
        try:
            return int(str(v).strip())
        except ValueError:
            return None
    tech = _TECH_WORDS.get(str(t.get("tech") or "").upper(), "")
    band = _band_num(t.get("band"))
    chan = t.get("chan")
    if band is None and isinstance(chan, str) and re.match(r"^\s*(band|b|n)\s*\d+\s*$", chan, re.I):
        band, t = _band_num(chan), dict(t, chan=None)      # "b20" / "band 20" / "n28" in the channel box
    _ID[0] += 1
    out = {"id": str(t.get("id") or "t%d%03d" % (int(time.time() * 1000 % 1e10), _ID[0] % 1000)),
           "tech": tech,
           "chan": num(t.get("chan")), "cid": num(t.get("cid", t.get("pci", t.get("bsic")))),
           "cell_id": num(t.get("cell_id")), "tac": num(t.get("tac", t.get("lac"))),
           "operator": str(t.get("operator") or "").strip()[:30], "label": str(t.get("label") or "")[:60],
           "note": str(t.get("note") or "")[:200], "auto_decode": bool(t.get("auto_decode")),
           "auto_df": bool(t.get("auto_df")), "priority": num(t.get("priority")) or 0,
           "source": t.get("source") or source, "added": t.get("added") or time.time()}
    if band is not None:
        out["band"] = band
        if not tech:
            return None, "a band needs its network (2G / 3G / 4G / 5G)"
        if tech == "GSM" and band not in (900, 1800):
            return None, "2G bands are 900 or 1800"
        if not out["label"] and is_scan(out):
            out["label"] = "Scan %s band %s%s" % ({"GSM": "2G", "UMTS": "3G", "LTE": "4G", "NR": "5G"}[tech],
                                                 "n" if tech == "NR" else "", band)
    if out["chan"] is None and out["cell_id"] is None and out["tac"] is None and not out["operator"] and band is None:
        return None, "give at least a channel, band, Cell ID, TAC / LAC or operator"
    return out, None


def _band_num(v):
    """20 / "20" / "B20" / "band 20" / "n28" / "1800" -> int, else None."""
    if v in (None, ""):
        return None
    m = re.match(r"^\s*(?:band|b|n)?\s*(\d+)\s*(?:mhz)?\s*$", str(v), re.I)
    return int(m.group(1)) if m else None


def _cell_targets(ts, c):
    """Targets made for exactly this cell (tech + channel + PCI/BSIC/PSC)."""
    return [x for x in ts if x.get("tech") == c.get("tech") and x.get("chan") == c.get("chan")
            and x.get("cid") is not None and x.get("cid") == c.get("cid")]



def targets_action(sup, b):
    """add / update / remove / clear / replace (the server API pushes its whole list with replace)."""
    act = b.get("action") or "add"
    with _LOCK:
        ts = read_targets()
        if act == "flag":                                     # the cell flag button: target on / off
            t, err = _norm_target(b.get("target") or {}, "cell")
            if err:
                return {"msg": err}
            mine = _cell_targets(ts, t)
            if mine:
                gone = {x["id"] for x in mine}
                ts = [x for x in ts if x["id"] not in gone]
                msg = "no longer a target"
            else:
                ts.append(t)
                TSEEN[t["id"]] = time.time()                  # you just picked it: no "target found" pop-up for it
                msg = "target added"
        elif act in ("add", "update"):
            items = b.get("targets") or [b.get("target") or b]
            n = same = 0
            for item in items:
                t, err = _norm_target(item, b.get("source") or "manual")
                if err:
                    return {"msg": err}
                old = next((x for x in ts if x["id"] != t["id"] and _same_key(x) == _same_key(t)), None)
                if old:                                       # already a target: keep the one there is
                    same += 1
                    continue
                ts = [x for x in ts if x["id"] != t["id"]] + [t]
                n += 1
            msg = "%d target(s) saved" % n + (" (%d already a target)" % same if same else "")
        elif act == "set":                                    # change some fields of one target
            old = next((x for x in ts if x["id"] == b.get("id")), None)
            if not old:
                return {"msg": "no such target"}
            t, err = _norm_target(dict(old, **(b.get("fields") or {})), old.get("source") or "manual")
            if err:
                return {"msg": err}
            t["added"] = old.get("added")
            ts = [t if x["id"] == t["id"] else x for x in ts]
            msg = "target %s saved" % (t.get("label") or t["id"])
        elif act == "remove":
            ids = set(b.get("ids") or [b.get("id")])
            ts = [x for x in ts if x["id"] not in ids]
            msg = "removed"
        elif act == "clear":
            src = b.get("source")
            ts = [x for x in ts if src and x.get("source") != src]
            msg = "targets cleared"
        elif act == "replace":
            src = b.get("source") or "server"
            keep = [x for x in ts if x.get("source") != src]
            new = []
            for item in b.get("targets") or []:
                t, err = _norm_target(item, src)
                if t:
                    new.append(t)
            ts = keep + new
            msg = "%d target(s) from %s" % (len(new), src)
            feeds = _read_json(fpath("targets.json"), {}).get("feeds", {})
            feeds[src] = {"t": time.time(), "n": len(new), "from": b.get("from") or ""}
        else:
            return {"msg": "unknown action"}
        doc = _read_json(fpath("targets.json"), {})
        if act == "replace":
            doc["feeds"] = feeds
        doc.update(targets=ts, updated=C.utc_iso())
        _write_json(fpath("targets.json"), doc)
    _CELL_CACHE["t"] = 0
    return {"msg": msg, "targets": ts}



def target_focus(sup, t, rows, dec):
    """Everything about ONE target on one card: the modems looking for it and the cells they hear, the SDR decode
    (full identity, timings, alerts) and the DF if it is pointed at one of its cells."""
    from dashboard.api.auto import plan_state
    from dashboard.api.cells import df_cell_key
    from dashboard.api.gps import gps_brief, true_of
    from dashboard.api.modems import modems_state
    from dashboard.status import df_state
    hits = [r for r in rows if t["id"] in r.get("target_ids", [])]
    keys = {r["key"] for r in hits} | {"%s:%s" % (r["tech"], r["chan"]) for r in hits}
    if t.get("tech") and t.get("chan") is not None:
        keys.add("%s:%s" % (t["tech"], t["chan"]))
        if t.get("cid") is not None:
            keys.add("%s:%s:%s" % (t["tech"], t["chan"], t["cid"]))
    drows = [d for d in dec.get("rows") or [] if d.get("key") in keys]
    alerts = [a for a in dec.get("alerts") or [] if a.get("key") in keys][-20:]
    # the modems: which are on, what they scan for this target, their last line
    try:
        mst = modems_state(sup)
    except Exception:                                    # noqa: BLE001
        mst = {"slots": []}
    from dashboard.api.auto import PLAN
    want = MP.covers(t, PLAN["plan"])
    mods = []
    for s in mst.get("slots") or []:
        if s.get("role") in ("off", ""):
            continue
        name = "Quectel" if s["slot"] == "quectel" else "Calyx"
        mods.append({"label": s.get("label"), "running": bool(s.get("running")), "role": s.get("role"),
                     "error": s.get("error") or "", "last": s.get("last") or "",
                     "for_this": "; ".join(p.split(": ", 1)[1] for p in want.split(" + ") if p.startswith(name + ":"))})
    # DF: on one of this target's cells?
    dfk = df_cell_key(sup)
    df = {"on": dfk in keys if dfk else False, "key": dfk, "running": sup.running("df"), "cells": sorted(
        r["key"] for r in hits if r.get("id") is not None)}
    if df["on"]:
        try:
            d = df_state(sup) or {}
        except Exception:                                # noqa: BLE001
            d = {}
        b = d.get("bearing") or {}
        df.update(bearing=b.get("bearing"), conf=b.get("conf"), utc=b.get("utc"), clone=b.get("clone"),
                  gain=getattr(sup, "df_gain_note", ""))
        try:
            g = gps_brief(sup)
            df["true"] = true_of(b.get("bearing"), g)
            df["gps"] = {"fresh": g.get("fresh"), "heading": g.get("heading")}
        except Exception:                                # noqa: BLE001
            pass
    return {"id": t["id"], "cells": hits, "decode": drows, "alerts": alerts, "modems": mods, "search": want,
            "plan": plan_state(), "df": df, "decode_running": sup.running("decode"),
            "decode_stale": bool(dec.get("stale"))}



def targets_state(sup, sel=""):
    """Every target with what it matches now: heard?, which cells, best level, decode / DF / alerts.
    sel = a target id: that target's full picture as "focus" (target_focus)."""
    rows = cells_rows(sup)
    dec = decode_status()
    alerts = dec.get("alerts") or []
    drows = {d.get("key"): d for d in dec.get("rows") or []}
    out = []
    now = time.time()
    from dashboard.api.auto import PLAN                  # (auto imports this file)
    plan_now = PLAN["plan"]
    for t in read_targets():
        if is_scan(t):                                   # a band to scan: how many cells the modems hear in it now
            inband = [r for r in rows if r["tech"] == t.get("tech") and r.get("t") and now - r["t"] <= HEARD_NOW_S
                      and cell_band(r["tech"], r["chan"]) == t["band"]]
            out.append(dict(t, scan=True, heard=False, n_cells=len(inband), search=MP.covers(t, plan_now),
                            power=max((r["power"] for r in inband if r.get("power") is not None), default=None),
                            best_level=max((r["rsrp"] for r in inband if r.get("rsrp") is not None), default=None)))
            continue
        hits = [r for r in rows if t["id"] in r.get("target_ids", [])
                and r.get("t") and now - r["t"] <= HEARD_NOW_S]         # heard NOW; older = "last heard ... ago"
        keys = [r["key"] for r in hits]
        best = max((r for r in hits if r.get("rsrp") is not None), key=lambda r: r["rsrp"], default=None)
        pw = max((r for r in hits if r.get("power") is not None), key=lambda r: r["power"], default={})
        sdr = max((r for r in hits if r.get("sdr_dbm") is not None), key=lambda r: r["sdr_dbm"], default=None)
        al = [a for a in alerts if a.get("key") in keys or any(a.get("key") == "%s:%s" % (r["tech"], r["chan"])
                                                                for r in hits)]
        dstat = sorted({r.get("decode") for r in hits if r.get("decode")})
        mism = [drows[k].get("mismatch") for k in keys if drows.get(k, {}).get("mismatch")]
        seen = TSEEN.get(t["id"])
        x = dict(t)
        x.update(heard=bool(hits), n_cells=len(hits), cells=", ".join(keys[:6]) + (" ..." if len(keys) > 6 else ""),
                 best_key=best["key"] if best else (keys[0] if keys else ""),
                 best_level=best["rsrp"] if best else None, by=", ".join(sorted({r["source"] for r in hits})),
                 last_heard=seen, ago_s=round(now - seen) if seen else None,
                 decode=", ".join(dstat), df=any(r.get("df") for r in hits), n_alerts=len(al),
                 last_alert=("%s: %s" % (al[-1]["kind"], al[-1]["text"])) if al else "",
                 mismatch="; ".join(mism), search=MP.covers(t, plan_now),
                 **{k: pw.get(k) for k in ("power", "trend", "trend_db_min", "power_parts", "power_note")},
                 sdr_dbm=sdr["sdr_dbm"] if sdr else None, sdr_vs_modem=sdr.get("sdr_vs_modem") if sdr else None)
        out.append(x)
    out.sort(key=lambda x: (not x["heard"], -(x.get("priority") or 0), x.get("label") or ""))
    doc = _read_json(fpath("targets.json"), {})
    feeds = [dict(v, source=k) for k, v in (doc.get("feeds") or {}).items()]
    srcs = {}
    for t in out:
        srcs[t.get("source") or "manual"] = srcs.get(t.get("source") or "manual", 0) + 1
    from dashboard.api.auto import plan_state            # (auto imports this file)
    focus = None
    pick = next((t for t in out if t["id"] == sel), None) or (out[0] if out else None)
    if pick:
        focus = target_focus(sup, pick, rows, dec)
    return {"focus": focus,"targets": out, "rows": [r for r in rows if r.get("target_ids") and r.get("t") and now - r["t"] <= HEARD_NOW_S], "feeds": feeds, "sources": srcs,
            "plan": plan_state(),
            "auto": AUTO["log"][::-1], "auto_enabled": settings()["auto"].get("enabled", True),
            "updated": doc.get("updated"), "heard": sum(1 for t in out if t["heard"]),
            "total": sum(1 for t in out if not t.get("scan")), "scans": sum(1 for t in out if t.get("scan"))}



def target_now(sup, b):
    """Decode now / DF now for one target, with the same rules as the form."""
    t = next((x for x in read_targets() if x["id"] == b.get("id")), None)
    if not t:
        return {"msg": "no such target"}
    spec = {k: t.get(k) for k in ("tech", "chan", "cid", "cell_id", "tac", "operator", "label")}
    return spec_action(sup, {"to": "df" if b.get("what") == "df" else "decode", "specs": [spec],
                             "save_unheard": False})



# ------------------------------------------------------------------------------------- cell specs (one form)
_TECH_WORDS = {"2G": "GSM", "GSM": "GSM", "4G": "LTE", "LTE": "LTE", "5G": "NR", "NR": "NR",
               "3G": "UMTS", "UMTS": "UMTS", "WCDMA": "UMTS"}

_SPEC_KEYS = {"kind": "tech", "tech": "tech", "rat": "tech",
              "chan": "chan", "channel": "chan", "earfcn": "chan", "arfcn": "chan", "nrarfcn": "chan",
              "uarfcn": "chan", "pci": "cid", "bsic": "cid", "psc": "cid", "id": "cid",
              "cell": "cell_id", "cellid": "cell_id", "cell_id": "cell_id", "eci": "cell_id", "nci": "cell_id",
              "ci": "cell_id", "tac": "tac", "lac": "tac", "op": "operator", "operator": "operator",
              "net": "operator", "label": "label", "name": "label", "note": "label"}



def parse_specs(text, tech=""):
    """Lines like  '4G 6400 268'  or  '4G 6400 cell=30802306 tac=49920 op=O2 label=mast 1'  -> (specs, errors).
    Bare numbers are the channel then the PCI / BSIC; key=value (or key:value) gives anything else."""
    specs, errs = [], []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        sp, nums, words = {"tech": tech}, [], []
        m = re.search(r"\b(?:label|name|note)\s*[=:]\s*", line, re.I)    # a label takes the rest of the line
        if m:
            sp["label"] = line[m.end():].strip().strip('"')
            line = line[:m.start()]
        toks = re.findall(r'(\w+)\s*[=:]\s*("[^"]*"|\S+)|(\S+)', line.replace(",", " ").replace(";", " "))
        for k, v, bare in toks:
            if k:
                key = _SPEC_KEYS.get(k.lower().replace("-", "_"))
                if not key:
                    errs.append("line %d: don't know %r" % (n, k))
                    continue
                v = v.strip('"')
                sp[key] = _TECH_WORDS.get(v.upper(), v) if key == "tech" else v
            elif bare.upper() in _TECH_WORDS:
                sp["tech"] = _TECH_WORDS[bare.upper()]
            elif re.fullmatch(r"\d+", bare):
                nums.append(bare)
            else:
                words.append(bare)
        for key, v in zip(("chan", "cid"), nums):
            sp.setdefault(key, v)
        if words and not sp.get("label"):
            sp["label"] = " ".join(words)
        sp["_line"] = n
        specs.append(sp)
    return specs, errs



def _spec_expect(t):
    e = {k: t.get(k) for k in ("cell_id", "tac", "operator") if t.get(k) not in (None, "")}
    return e or None



def resolve_spec(sup, t, rows=None):
    """-> (cells, how). A spec with kind + channel + PCI/BSIC is used as it is; anything else is looked up in the
    cells the modems / SDR hear now (any of channel, Cell ID, TAC, operator)."""
    if t.get("tech") and t.get("chan") is not None and t.get("cid") is not None:
        return [{"tech": t["tech"], "chan": t["chan"], "id": t["cid"], "cell_id": t.get("cell_id"),
                 "operator": t.get("operator") or "", "rsrp": None}], "given"
    rows = cells_rows(sup, light=True) if rows is None else rows
    hits = [r for r in rows if match_targets(r, [t])]
    return hits, "heard"



def spec_action(sup, b):
    """One form for Decode, DF and Targets. b: {to: decode|df|target, tech, text (many lines) | specs [..],
    auto_decode, auto_df, save_unheard}."""
    to = b.get("to") or "decode"
    specs = list(b.get("specs") or [])
    perrs = []
    if b.get("text"):
        more, perrs = parse_specs(b["text"], b.get("tech") or "")
        specs += more
    if not specs:
        return {"msg": "; ".join(perrs) or "nothing to add - fill in the form or paste some lines", "ok": False}
    msgs, ok = list(perrs), 0
    norm = []
    for sp in specs:
        t, err = _norm_target(sp, b.get("source") or "manual")
        if err:
            msgs.append("line %s: %s" % (sp.get("_line", "-"), err))
            continue
        if t["chan"] is not None and t["tech"]:
            if _mhz(t["tech"], t["chan"]) is None:
                msgs.append("%s channel %s is not a downlink channel" % (t["tech"], t["chan"]))
                continue
        elif t["chan"] is not None:
            msgs.append("line %s: pick 2G / 3G / 4G / 5G for channel %s" % (sp.get("_line", "-"), t["chan"]))
            continue
        norm.append(t)
    if to == "target":
        for t in norm:
            t["auto_decode"] = bool(b.get("auto_decode", t.get("auto_decode")))
            t["auto_df"] = bool(b.get("auto_df", t.get("auto_df")))
        if norm:
            targets_action(sup, {"action": "add", "targets": norm, "source": b.get("source") or "manual"})
            msgs.insert(0, "%d target(s) saved" % len(norm))
        return {"msg": "; ".join(msgs), "ok": bool(norm)}
    rows = cells_rows(sup, light=True)
    unheard = []
    if to == "decode":
        entries = []
        for t in norm:
            if t["tech"] and t["chan"] is not None and t["cid"] is None and t["cell_id"] is None and t["tac"] is None:
                cells, how = [{"tech": t["tech"], "chan": t["chan"], "id": None}], "channel"   # every cell on it
            else:
                cells, how = resolve_spec(sup, t, rows)
            if not cells and t["tech"] and t["chan"] is not None:
                cells = [{"tech": t["tech"], "chan": t["chan"], "id": None}]          # every cell on the channel
                how = "channel"
                unheard.append(t)                                                     # .. and find it later
            elif not cells:
                unheard.append(t)
            for c in cells:
                entries.append({"tech": c["tech"], "chan": c["chan"], "id": c["id"], "label": t.get("label") or "",
                                "modem_dbm": c.get("rsrp"), "expect": _spec_expect(t),
                                "source": "form (%s)" % how})
        if entries:
            msgs.insert(0, decode_action(sup, {"action": "add", "entries": entries}))
            ok = len(entries)
    elif to == "df":
        if len(norm) > 1:
            msgs.append("DF follows one cell - used the first that is heard")
        for t in norm:
            cells, how = resolve_spec(sup, t, rows)
            if t["tech"] == "LTE":
                cells = [c for c in cells if c.get("id") is not None]
            if cells:
                r = max(cells, key=lambda r: r.get("rsrp") if r.get("rsrp") is not None else -999)
                msgs.insert(0, "DF on %s:%s:%s - %s" % (r["tech"], r["chan"], r["id"], df_cell(sup, r)))
                ok = 1
                break
            unheard.append(t)
        else:
            unheard = unheard[:1]
    if unheard and b.get("save_unheard", True):
        for t in unheard:
            t["auto_decode"] = to == "decode"
            t["auto_df"] = to == "df"
            t["label"] = t.get("label") or "from %s form" % to
        targets_action(sup, {"action": "add", "targets": unheard, "source": "manual"})
        msgs.append("%d not heard yet - saved as target(s) with auto-%s, they start when a modem hears them" % (
            len(unheard), "decode" if to == "decode" else "DF"))
    return {"msg": "; ".join(m for m in msgs if m) or "nothing done", "ok": bool(ok)}



def df_cell(sup, r):
    if r["tech"] == "LTE":
        return sup.set_manual_target({"earfcn": r["chan"], "pci": r["id"], "cell_id": r.get("cell_id"),
                                      "operator": r.get("operator")})
    return sup.set_freq_target({"tech": r["tech"], "chan": r["chan"], "id": r["id"], "operator": r.get("operator"),
                                "cell_id": r.get("cell_id")})

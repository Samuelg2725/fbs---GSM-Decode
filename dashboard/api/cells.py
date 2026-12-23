"""ONE table of every cell the modems hear, joined with the SDR decodes, the decode service and the targets."""
import time

import core.gain_learn as G
import dashboard.api.power as PW
import dashboard.terminal as DB
from dashboard.api.base import HEARD_NOW_S, HIT_GAP_S, HITS, TSEEN, _CELL_CACHE, fpath, target_auto
from dashboard.api.channels import _ident_text, _mhz, umts_band
from dashboard.api.lists import _wkey, decode_status, match_targets, read_targets, read_watch


# ------------------------------------------------------------------------------------------------------ cells
def _quectel_lte(path, fresh_s):
    """4G rows the Quectel wrote into modem5g_cells.csv (rat LTE) - same shape as DB.modem_cells."""
    now, out = time.time(), {}
    for line in DB.tail(path, 4000):
        f = line.strip().split(",")
        if len(f) < 17 or f[2] != "LTE":
            continue
        try:
            earfcn, pci = int(f[3]), int(f[6])
            rsrp = int(f[11]) if f[11] else None
        except ValueError:
            continue
        e = DB._epoch(f[0])
        if fresh_s is not None and (e is None or e < now - fresh_s):
            continue
        out[(earfcn, pci)] = {"earfcn": earfcn, "pci": pci, "plmn": f[8], "operator": f[7], "tac": f[9],
                              "cell_id": f[10] or None, "level": rsrp, "rsrq": f[12], "t": e,
                              "seen": time.strftime("%H:%M:%S", time.localtime(e)) if e else ""}
    return list(out.values())



def cells_rows(sup, light=False):
    """Every cell the modems hear now (2G, 4G, 5G) plus the ones the decode service found, one row each."""
    if light and time.time() - _CELL_CACHE["t"] < 3:
        return _CELL_CACHE["rows"]
    rows = {}

    def put(tech, chan, cid, **kw):
        key = "%s:%s:%s" % (tech, chan, cid)
        r = rows.get(key)
        if r is None:
            r = rows[key] = {"key": key, "tech": tech, "chan": chan, "id": cid, "operator": "", "cell_id": None,
                             "tac": "", "rsrp": None, "rsrq": "", "seen": "", "t": None, "source": ""}
        lvl = kw.pop("rsrp", None)
        src = kw.pop("source", "")
        t = kw.pop("t", None)
        if src in ("Calyx", "Quectel"):
            PW.note(key, src, t, lvl)
        if lvl is not None and (r["rsrp"] is None or (t or 0) >= (r["t"] or 0)):
            r["rsrp"] = lvl
        if t and (r["t"] or 0) < t:
            r["t"] = t
            r["seen"] = time.strftime("%H:%M:%S", time.localtime(t))
        r["source"] = ", ".join(sorted(set(filter(None, r["source"].split(", ") + [src]))))
        for k, v in kw.items():
            if v not in (None, "") and r.get(k) in (None, ""):
                r[k] = v
        return r

    for m in DB.modem_cells(fpath("modem_cells.csv"), fresh_s=90):
        put("LTE", m["earfcn"], m["pci"], operator=DB.operator_of(m["plmn"]), plmn=m["plmn"], cell_id=m["cell_id"],
            rsrp=m["level"], rsrq=m["rsrq"], t=_seen_epoch(m.get("seen")), source="Calyx")
    for g in DB.modem_gsm_cells(fpath("modem_cells.csv"), fresh_s=90):
        put("GSM", g["arfcn"], g["bsic"], operator=DB.operator_of(g["plmn"]), plmn=g["plmn"], cell_id=g["cell_id"],
            tac=g["lac"], rsrp=g["level"], t=_seen_epoch(g.get("seen")), source="Calyx")
    for u in DB.modem_umts_cells(fpath("modem_cells.csv"), fresh_s=90):
        put("UMTS", u["arfcn"], u["bsic"], operator=DB.operator_of(u["plmn"]), plmn=u["plmn"],
            cell_id=u["cell_id"], tac=u["lac"], rsrp=u["level"], t=_seen_epoch(u.get("seen")), source="Calyx")
    for n in DB.modem_nr_cells(fpath("modem5g_cells.csv"), fresh_s=400):
        put("NR", n["arfcn"], n["pci"], operator=n["operator"], band=n["band"], cell_id=n["cell_id"], tac=n["tac"],
            rsrp=n["rsrp"], rsrq=n["rsrq"], t=_seen_epoch(n.get("seen")), source="Quectel")
    for q in _quectel_lte(fpath("modem5g_cells.csv"), 400):
        put("LTE", q["earfcn"], q["pci"], operator=q["operator"] or DB.operator_of(q["plmn"]), cell_id=q["cell_id"],
            tac=q["tac"], rsrp=q["level"], rsrq=q["rsrq"], t=q["t"], source="Quectel")
    sdr = DB.sdr_cells(fpath("lte_cells.csv"), since=sup.t0)
    for (ua, psc), u in DB.sdr_umts_cells(fpath("umts_cells.csv"), since=sup.t0).items():
        try:
            lvl = float(u.get("rscp_dbfs") or "")
        except ValueError:
            lvl = None
        cid = u.get("cell_id") or ""
        put("UMTS", ua, psc, operator=u.get("operator") or "", plmn=(u.get("mcc") or "") + (u.get("mnc") or ""),
            cell_id=int(cid) if cid.isdigit() else None, tac=u.get("lac") or "", t=u.get("_t"),
            source="SDR 3G scan", sdr_dbfs=lvl, ecio=u.get("ecio") or "")
    dec = decode_status()
    watch = {_wkey(e) for e in read_watch()["entries"]}
    for d in dec.get("rows", []):
        if d.get("id") is None:
            continue
        r = put(d["tech"], d["chan"], d["id"], source="SDR decode", t=d.get("last_seen"))
        if d.get("rsrp_ok") and d.get("rsrp_dbfs") is not None and d.get("rsrp_gain") is not None:
            PW.note(r["key"], "SDR", d.get("rsrp_t"), d["rsrp_dbfs"] - d["rsrp_gain"])
        x = d.get("ident") or {}
        r.setdefault("operator", "")
        if not r["operator"]:
            r["operator"] = x.get("operator") or ""
    df_key = df_cell_key(sup)
    targets = read_targets()
    model = model_rs = None
    if not light:
        model, model_rs = G.model(), G.model(kind="rsrp")
    for r in rows.values():
        tech, chan, cid = r["tech"], r["chan"], r["id"]
        r["band"] = r.get("band") or (("3G B%s" % (umts_band(chan)[0] or "?")) if tech == "UMTS"
                                      else G.band_of(tech, chan))
        mhz = _mhz(tech, chan)
        r["mhz"] = round(mhz, 2) if mhz else None
        s = sdr.get((chan, cid)) if tech == "LTE" else None
        if tech == "UMTS" and "SDR 3G scan" in r["source"]:
            s = {"cell_id": r["cell_id"], "operator": r["operator"]}
        r["sdr"] = bool(s)
        dk = "%s:%s:%s" % (tech, chan, cid)
        d = next((x for x in dec.get("rows", []) if x.get("key") == dk), None)
        r["watched"] = dk in watch or ("%s:%s" % (tech, chan)) in watch
        r["decode"] = (d or {}).get("status") or ("watching" if r["watched"] else "")
        r["identity"] = _ident_text(tech, (d or {}).get("ident")) or (
            "Cell ID %s %s" % (s.get("cell_id"), s.get("operator") or "") if s else "")
        if d and d.get("ident"):
            x = d["ident"]
            r["cell_id"] = r["cell_id"] or x.get("cell_id") or x.get("cid") or x.get("nci")
            r["tac"] = r["tac"] or x.get("tac") or x.get("lac") or ""
        r["alerts"] = len([a for a in dec.get("alerts", []) if a.get("key") == dk])
        # the power baseline: the blade's reading on the modem's dBm scale. Best: the cell's own RSRP from the blade
        # (like for like with the modem's RSRP); else the whole channel's level. Either needs a learned band offset.
        b = None
        if model_rs is not None and d and d.get("rsrp_dbfs") is not None and d.get("rsrp_gain") is not None \
                and d.get("rsrp_ok") and time.time() - (d.get("rsrp_t") or 0) < 120:
            b = G.modem_scale(tech, chan, d["rsrp_gain"], d["rsrp_dbfs"], _model=model_rs, kind="rsrp", cid=cid)
            if b:
                b.update(kind="RSRP", gain=d["rsrp_gain"], level=d["rsrp_dbfs"], sinr=d.get("rsrp_sinr"))
        if (b is None or b["dbm"] is None) and model is not None and d and d.get("level") is not None \
                and d.get("gain") is not None and time.time() - (d.get("last_seen") or 0) < 120:   # blade idle: none
            b2 = G.modem_scale(tech, chan, d["gain"], d["level"], _model=model)
            if b2 and (b is None or b2["dbm"] is not None):
                b = dict(b2, kind="channel level", gain=d["gain"], level=d["level"])
        if b:
            r["sdr_rel"], r["sdr_dbm"], r["sdr_pairs"], r["sdr_kind"] = b["rel"], b["dbm"], b["n"], b["kind"]
            r["sdr_gain"], r["sdr_level"], r["sdr_sinr"] = b["gain"], b["level"], b.get("sinr")
            r["sdr_own"] = bool(b.get("own"))
            if b["dbm"] is not None and r["rsrp"] is not None:
                r["sdr_vs_modem"] = round(b["dbm"] - r["rsrp"], 1)
        if not light:                                    # the one power number: modems + SDR averaged, and its trend
            mb = model_rs.get(r["band"])
            off = G.offset_for(mb, d.get("rsrp_gain") if d else None, chan, cid) if mb and mb["n"] >= G.MIN_PAIRS else None
            p = PW.combined(dk, off)
            r["power"] = p["dbm"] if p else r["rsrp"]      # nothing in the last 90 s: the last reading there is
            r["trend"], r["trend_db_min"] = (p["trend"], p["db_min"]) if p else ("", None)
            r["power_parts"], r["power_note"] = (p["parts"], p["left_out"]) if p else ({}, "")
        r["df"] = dk == df_key
        m = match_targets(r, targets)
        for t in m:
            if r["t"] and r["t"] > TSEEN.get(t["id"], 0):
                prev = TSEEN.get(t["id"], 0)
                TSEEN[t["id"]] = r["t"]
                if r["t"] - prev > HIT_GAP_S and time.time() - r["t"] < HEARD_NOW_S:   # old hearings: no pop-up
                    note_hit(t, r, first=not prev)
        r["target"] = ", ".join(t.get("label") or t["id"] for t in m)
        r["target_ids"] = [t["id"] for t in m]
        r["flagged"] = any(t.get("tech") == tech and t.get("chan") == chan and t.get("cid") is not None
                           and t.get("cid") == cid for t in m)
        if model is not None and tech != "UMTS":
            g, how = G.suggest(tech, chan, cid, r["rsrp"], _model=model)
            r["start_gain"] = g
            r["start_gain_how"] = how or ""
        r["age_s"] = round(time.time() - r["t"]) if r["t"] else None
    out = sorted(rows.values(), key=lambda r: ({"GSM": 0, "UMTS": 1, "LTE": 2, "NR": 3}[r["tech"]], r["chan"], r["id"]))
    PW.prune()
    _CELL_CACHE.update(t=time.time(), rows=out)
    return out



def note_hit(t, r, first):
    """A target was heard (first time, or again after a quiet spell): an event for the pop-up on every page."""
    HITS.append({"id": "%s@%d" % (t["id"], int(r["t"])), "t": r["t"], "target_id": t["id"],
                 "label": t.get("label") or "", "key": r["key"], "tech": r["tech"], "chan": r["chan"], "cid": r["id"],
                 "cell_id": r.get("cell_id"), "operator": r.get("operator") or "", "rsrp": r.get("rsrp"),
                 "by": r.get("source") or "", "again": not first, "auto_df": target_auto(t)[1],
                 "auto_decode": target_auto(t)[0]})
    del HITS[:-50]



def _seen_epoch(hms):
    """'HH:MM:SS' (local, today) -> epoch."""
    if not hms:
        return None
    try:
        h, m, s = (int(x) for x in hms.split(":"))
    except ValueError:
        return None
    lt = time.localtime()
    e = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, s, 0, 0, -1))
    return e - 86400 if e > time.time() + 60 else e



def df_cell_key(sup):
    try:
        if sup.df_mode == "freq" and sup.freq_target:
            f = sup.freq_target
            return "%s:%s:%s" % (f["tech"], f["chan"], f.get("id"))
        if sup.df_mode == "wifi":
            return None
        t = DB.read_target(sup.df_target_path()) or {}
        if t.get("earfcn") is not None:
            return "LTE:%s:%s" % (t["earfcn"], t.get("pci"))
    except Exception:                                    # noqa: BLE001
        return None
    return None

"""Each scan tool's CSV results, joined with the decode times from its log."""
import csv
import os
import re
import time

import dashboard.terminal as DB
from dashboard.logs.timings import _RE_DEC
from dashboard.tools import TOOLBYK


# ---- per-tool result tables: read each scan tool's CSV + join the decode-time/RX share from its log ---------
RESULTS = {
    "lte": {"csv": "lte_cells.csv", "key": "pci",
            "cols": [("Loop", "pass"), ("EARFCN", "earfcn"), ("MHz", "mhz"), ("Band", "band"), ("PCI", "pci"),
                     ("Operator", "operator"), ("Cell ID", "cell_id"), ("eNB", "enb"), ("Sector", "sector"),
                     ("TAC", "tac"), ("Width", "width_mhz"), ("Status", "status"), ("Found by", "found_by")]},
    "nr": {"csv": "nr_cells.csv", "key": "pci",
           "cols": [("Loop", "pass"), ("SSB MHz", "ssb_mhz"), ("NR-ARFCN", "nr_arfcn"), ("Band", "band"),
                    ("PCI", "pci"), ("Beams", "beams"), ("Type", "cell_type"), ("Operator", "operator"),
                    ("TAC", "tac"), ("NCI", "nci"), ("Strength", "strength"), ("Status", "status")]},
    "umts": {"csv": "umts_cells.csv", "key": ("uarfcn", "psc"), "extra": False,
             "cols": [("Loop", "pass"), ("UARFCN", "uarfcn"), ("MHz", "mhz"), ("Band", "band"), ("PSC", "psc"),
                      ("Operator", "operator"), ("LAC", "lac"), ("RAC", "rac"), ("Cell ID", "cell_id"),
                      ("RNC", "rnc"), ("C-ID", "cid"), ("Ec/Io", "ecio"), ("Power dBFS", "rscp_dbfs"),
                      ("SIBs", "sibs"), ("Status", "status")]},
    "gsm": {"csv": "gsm_cells.csv", "key": "arfcn",
            "cols": [("Loop", "pass"), ("ARFCN", "arfcn"), ("MHz", "mhz"), ("Operator", "operator"),
                     ("MCC", "mcc"), ("MNC", "mnc"), ("LAC", "lac"), ("Cell ID", "cell_id"), ("Power", "power")]},
    "wifi": {"csv": "wifi_aps.csv", "key": "bssid", "utc": "time_utc",
             "cols": [("Sweep", "sweep"), ("SSID", "ssid"), ("BSSID", "bssid"), ("Maker / device", "device"),
                      ("Band", "band_ghz"), ("Ch", "channel"), ("Width", "width_mhz"), ("Security", "security"),
                      ("Std", "standards"), ("SNR", "snr_db"), ("Beacons", "beacons"),
                      ("Last heard", "last_seen_utc")]},
    "modem": {"csv": "modem_cells.csv", "key": ("freq", "pci_or_bsic"), "where": ("rat", "LTE"), "extra": False,
              "cols": [("EARFCN", "freq"), ("PCI", "pci_or_bsic"), ("Operator", "plmn"), ("TAC", "tac_or_lac"),
                       ("Cell ID", "cell_id"), ("eNB", "enb"), ("Sector", "sector"), ("RSRP", "level_dbm"),
                       ("RSRQ", "rsrq"), ("Barred", "barred"), ("Last seen", "utc")]},
    "modem3g": {"csv": "modem_cells.csv", "key": ("freq", "pci_or_bsic"), "where": ("rat", "UMTS"), "extra": False,
                "label": "3G cells (Calyx)",
                "cols": [("UARFCN", "freq"), ("PSC", "pci_or_bsic"), ("Operator", "plmn"), ("LAC", "tac_or_lac"),
                         ("Cell ID", "cell_id"), ("RSCP", "level_dbm"), ("Ec/Io", "rsrq"), ("Last seen", "utc")]},
    "modem2g": {"csv": "modem_cells.csv", "key": ("freq", "pci_or_bsic"), "where": ("rat", "GSM"), "extra": False,
                "cols": [("ARFCN", "freq"), ("BSIC", "pci_or_bsic"), ("Operator", "plmn"), ("LAC", "tac_or_lac"),
                         ("Cell ID", "cell_id"), ("RSSI", "level_dbm"), ("Last seen", "utc")]},
    "modem5g": {"csv": "modem5g_cells.csv", "key": "cellkey", "extra": False,
                "cols": [("Sweep", "pass"), ("Tech", "rat"), ("Channel", "arfcn"), ("MHz", "mhz"), ("Band", "band"),
                         ("PCI", "pci"), ("Operator", "operator"), ("Cell ID", "cell_id"), ("TAC", "tac"),
                         ("RSRP", "rsrp"), ("RSRQ", "rsrq"), ("Last seen", "utc"), ("Sweep s", "scan_s")]},
}

_RE_RX = re.compile(r"RX1 (\d+)% ?/ ?RX2 (\d+)%")



def _decode_extra(sup, tool):
    """Per-key decode time (ms) and RX1/RX2 share parsed from a tool's log, to add as columns in its table.
    Keyed by PCI (lte/nr), ARFCN (gsm) or channel (wifi) - whatever the timing line names."""
    ms, rx = {}, {}
    for line in DB.tail(os.path.join(sup.logdir, "%s.log" % tool), 600):
        m = _RE_DEC.search(line)
        if m:
            tok = m.group(1).split()                         # e.g. "PCI 268" / "ARFCN 13" / "ch 6" / "PCI 431 SIB1"
            if len(tok) >= 2 and tok[1].isdigit():
                ms[tok[1]] = round(float(m.group(2)))
        r = _RE_RX.search(line)
        if r and "PCI" in line:
            p = re.search(r"PCI (\d+)", line)
            if p:
                rx[p.group(1)] = "%s/%s" % (r.group(1), r.group(2))
    return ms, rx



def _results(sup, since):
    """A results table for each running scan tool, read from its CSV (this session's rows), with decode-ms and
    RX1/RX2 columns joined from the log. This is the terminal's result table, in the browser."""
    out = {}
    for tool, cfg in RESULTS.items():
        path = os.path.join(sup.field, cfg["csv"])
        try:
            recent = os.path.getmtime(path) > time.time() - 900
        except OSError:
            recent = False
        if not (sup.running(tool) or recent):                # running now, or wrote results in the last ~15 min
            continue
        if not os.path.exists(path):
            out[tool] = {"label": cfg.get("label") or TOOLBYK[tool]["label"], "cols": [c[0] for c in cfg["cols"]], "rows": [],
                         "note": "no results yet"}
            continue
        utc_col = cfg.get("utc", "utc")
        best = {}
        try:
            with open(path) as fh:
                for r in csv.DictReader(fh):
                    e = DB._epoch(r.get(utc_col))
                    if since is not None and (e is None or e < since - 1):
                        continue
                    w = cfg.get("where")
                    if w and r.get(w[0]) != w[1]:
                        continue                           # a shared CSV: only this tool's kind of row
                    kc = cfg["key"]
                    best[tuple(r.get(x) for x in kc) if isinstance(kc, tuple) else r.get(kc)] = r  # last row wins
        except OSError:
            continue
        extra = cfg.get("extra", True)                   # the modem tables have no SDR decode-ms / RX1-RX2
        ms, rx = _decode_extra(sup, tool) if extra else ({}, {})
        cols = [c[0] for c in cfg["cols"]] + ((["RX1/RX2", "decode ms"] if tool in ("lte", "nr") else ["decode ms"])
                                              if extra else [])
        rows = []
        for r in best.values():
            row = []
            for _lbl, src in cfg["cols"]:
                v = r.get(src, "")
                if src == "plmn" and v and v.isdigit():
                    v = DB.operator_of(v) or v                # 23410 -> O2
                if (src == "utc" or src.endswith("_utc")) and isinstance(v, str) and len(v) >= 19 and v[10] == "T":
                    v = v[11:19]                          # show a UTC stamp as just HH:MM:SS
                row.append(v)
            k = str(r.get(cfg["key"], "")) if not isinstance(cfg["key"], tuple) else ""
            if extra:
                if tool in ("lte", "nr"):
                    row.append(rx.get(k, ""))
                row.append(ms.get(k, ""))
            rows.append(row)
        out[tool] = {"label": cfg.get("label") or TOOLBYK[tool]["label"], "cols": cols, "rows": rows}
    return out

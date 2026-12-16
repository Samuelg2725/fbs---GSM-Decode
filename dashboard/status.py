"""The classic page's live state: merged cells, DF state, Wi-Fi bearings, stream stats."""
import csv
import glob
import os
import re
import shutil
import time

import dashboard.terminal as DB
from dashboard.logs.attempts import _attempts
from dashboard.logs.results import _results
from dashboard.logs.timings import _timings
from dashboard.recording import REC, _ANSI, _pcaps, _record_snapshot, _records
from dashboard.stats import cpu_percent, cpu_temp, mem_mb
from dashboard.tools import TOOLS


# --------------------------------------------------------------------------------------------- state assembly
_CAL_TECH = {"GSM": "gsm", "NR": "nr", "UMTS": "umts"}



def freq_label(f):
    """The label df/blade.py writes into df.csv for a frequency-mode 2G/3G/5G target."""
    return {"GSM": "GSM ARFCN %s", "UMTS": "3G UARFCN %s"}.get(f["tech"], "5G NR-ARFCN %s") % f["chan"]



def _freq_rows(path, label, since, secs=None):
    """df.csv readings for one frequency-mode target this session, newest first, shaped like the per-burst rows
    the zero button reads (t_full, dphi, bearing, frame)."""
    out = []
    for line in reversed(DB.tail(path, 3000)):
        f = line.strip().split(",")
        if len(f) < 6 or not (f[1] == label or f[1].startswith(label + " ")):
            continue
        e = DB._epoch(f[0])
        if e is None or e < since:
            break
        out.append({"t_full": f[0], "dphi": f[5], "bearing": f[3],
                    "frame": "strong" if _float(f[4]) > 0.6 else ""})
    return out



def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0



def merged_cells(field, since=None):
    """The one target list: every 4G cell (plus the SDR-decoded flag, only SDR decodes from this session), 2G cell
    (CALYX 2G scan) and 5G cell (Quectel scan) heard recently, as rows with a `tech` column."""
    sdr = DB.sdr_cells(os.path.join(field, "lte_cells.csv"), since=since)
    modem = DB.modem_cells(os.path.join(field, "modem_cells.csv"), fresh_s=35)   # only cells seen in the last ~3 scans
    rows = []
    for m in modem:
        row = sdr.get((m["earfcn"], m["pci"]))
        su = (row or {}).get("utc") or ""
        rows.append({"tech": "LTE", "chan": m["earfcn"], "id": m["pci"],
                     "earfcn": m["earfcn"], "pci": m["pci"], "operator": DB.operator_of(m["plmn"]),
                     "cell_id": m["cell_id"], "rsrp": m["level"], "rsrq": m["rsrq"],
                     "decoded": bool(row), "modem_seen": m.get("seen", ""),
                     "sdr_seen": su[11:19] if len(su) >= 19 and su[10] == "T" else ""})
    # 2G scan loops ~12 s; a 5G sweep takes 37-120 s - keep a few passes' worth of each
    for g in DB.modem_gsm_cells(os.path.join(field, "modem_cells.csv"), fresh_s=45):
        rows.append({"tech": "GSM", "chan": g["arfcn"], "id": g["bsic"], "operator": DB.operator_of(g["plmn"]),
                     "cell_id": g["cell_id"], "rsrp": g["level"], "rsrq": "", "decoded": False,
                     "modem_seen": g["seen"], "sdr_seen": ""})
    for n in DB.modem_nr_cells(os.path.join(field, "modem5g_cells.csv"), fresh_s=300):
        rows.append({"tech": "NR", "chan": n["arfcn"], "id": n["pci"], "operator": n["operator"],
                     "band": n["band"], "cell_id": n["cell_id"], "rsrp": n["rsrp"], "rsrq": n["rsrq"],
                     "decoded": False, "modem_seen": n["seen"], "sdr_seen": ""})
    return rows



_HW = {"t": 0, "v": {}}



def hw_present():
    """What is plugged in, from sysfs (cached 5 s): the BladeRF (USB 2cf0), the Quectel (2c7c) and how many other
    USB modems with serial ports (the Calyx units). Cheap - no device is opened."""
    if time.time() - _HW["t"] < 5:
        return _HW["v"]
    blade = quectel = False
    other = 0
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            v = open(os.path.join(d, "idVendor")).read().strip().lower()
        except OSError:
            continue
        if v == "2cf0":
            blade = True
        elif v == "2c7c":
            quectel = True
        elif v == "1546":                                # u-blox GPS (ZED-F9R): not a modem
            continue
        elif glob.glob(os.path.join(d, "*", "ttyUSB*")) or glob.glob(os.path.join(d, "*", "tty", "ttyACM*")):
            other += 1
    _HW.update(t=time.time(), v={"blade": blade, "quectel": quectel, "modems": other})
    return _HW["v"]



def target_mhz(t):
    """Downlink centre frequency (MHz) of a DF target - 2G ARFCN, 5G NR-ARFCN or 4G EARFCN - or None."""
    try:
        if t.get("freq"):
            import df.blade as D
            if t.get("tech") == "UMTS":
                import umts.phy as U
                return U.uarfcn_mhz(int(t["chan"]))
            return D.gsm_arfcn_to_mhz(int(t["chan"])) if t.get("tech") == "GSM" else D.nr_arfcn_to_mhz(int(t["chan"]))
        if t.get("earfcn") is not None:
            import lte.decode as L
            return L.earfcn_to_mhz(int(t["earfcn"]))
    except Exception:
        return None
    return None



def _spacing_check(t, spacing):
    """Mark whether the antenna spacing is under half a wavelength for this target (else bearings are ambiguous)."""
    mhz = target_mhz(t)
    if mhz:
        half = 299792458.0 / (mhz * 1e6) / 2
        t["mhz"] = round(mhz, 2)
        t["half_wave_mm"] = round(half * 1000)
        t["spacing_ok"] = spacing <= half * 1.02



def df_state(sup, tgt=None):
    """What DF is pointed at, its latest bearing, bursts, stream figures and calibration."""
    field = sup.field
    if tgt is None:
        tgt = DB.read_target(sup.df_target_path())
    df = None
    if sup.df_mode == "wifi" and sup.wifi_target:
        w = dict(sup.wifi_target, wifi=True)
        lam_half_m = 299792458.0 / (_wifi_mhz(w["band"], w["channel"]) * 1e6) / 2
        w["half_wave_mm"] = round(lam_half_m * 1000)
        w["spacing_ok"] = sup.spacing <= lam_half_m * 1.02
        df = {"target": w, "bearing": _latest_wifi_bearing(os.path.join(field, "df.csv"), w["mac"]),
              "bursts": _wifi_bursts(os.path.join(field, "df_bursts.csv"), w["mac"], sup.t0),
              "stream": _stream_stats(sup) if sup.running("df") else None}
    elif sup.df_mode == "freq" and sup.freq_target:
        f = sup.freq_target
        gated = f.get("id") is not None
        df = {"target": dict(f, freq=True, gated=gated),
              "bearing": DB.latest_freq_bearing(os.path.join(field, "df.csv"), freq_label(f), since=sup.t0),
              "bursts": _wifi_bursts(os.path.join(field, "df_bursts.csv"), "%s:%s:%s" % (
                  _CAL_TECH[f["tech"]], f["chan"], f["id"]), sup.t0) if gated else [],
              "stream": _stream_stats(sup) if sup.running("df") else None}
    elif tgt and tgt.get("earfcn") is not None and tgt.get("pci") is not None:
        b = DB.latest_bearing(os.path.join(field, "df.csv"), tgt["earfcn"], tgt["pci"])
        df = {"target": tgt, "bearing": b,
              "bursts": _wifi_bursts(os.path.join(field, "df_bursts.csv"),
                                     "lte:%s:%s" % (tgt["earfcn"], tgt["pci"]), sup.t0)}
    if df is not None and not df["target"].get("wifi"):
        _spacing_check(df["target"], sup.spacing)
    if df is not None:
        ck, _bk = sup.cal_key()
        df["cal"] = dict(sup.cal_table().get(ck) or {}, key=ck) if ck else None
    return df



def build_state(sup):
    field = sup.field
    tgt = DB.read_target(sup.df_target_path())
    jobs = sup.status()
    # which running jobs hold the BladeRF (the SDR scans, Direction find, compare/sync) - used both to decide
    # whether we can safely read the blade's temperature and to total the host CPU they are costing.
    blade_keys = [t["k"] for t in TOOLS if t.get("sdr")] + ["df"]
    blade_busy = any(jobs.get(k, {}).get("running") for k in blade_keys)
    sdr_cpu = sum(jobs[k]["cpu"] for k in blade_keys if jobs.get(k, {}).get("cpu") is not None)
    cores = os.cpu_count() or 1
    wp = cpu_percent()                                  # whole-PC 0-100 (matches top's %Cpu(s) header)
    sys_stats = {"cpu": wp, "cores": cores,
                 # top-style total: busy summed across every core, so it can read up to cores*100 like top's
                 # per-process %CPU (a scan pinning ~3 cores shows ~300%).
                 "cpu_total": round(wp * cores) if wp is not None else None,
                 "load": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                 "temp": cpu_temp(), "blade_busy": blade_busy,
                 "sdr_cpu": round(sdr_cpu, 1) if blade_busy else None}
    total, used = mem_mb()
    sys_stats["mem_total"], sys_stats["mem_used"] = total, used
    try:
        du = shutil.disk_usage(field)
        sys_stats["disk_free_gb"] = round(du.free / 1e9, 1)
        sys_stats["disk_pct"] = round(100.0 * du.used / du.total)
    except OSError:
        pass
    df = df_state(sup, tgt)
    logs = {}
    for n in ["df"] + [t["k"] for t in TOOLS]:
        p = os.path.join(sup.logdir, "%s.log" % n)
        try:
            recent = os.path.getmtime(p) > time.time() - 900    # a one-shot tool's output stays visible ~15 min
        except OSError:
            recent = False
        if sup.running(n) or recent:                       # running now, or finished recently (don't lose output)
            logs[n] = [_ANSI.sub("", ln) for ln in DB.tail(p, 600)]   # the full terminal scrollback, colours stripped
    try:
        cells_age = round(time.time() - max(os.path.getmtime(os.path.join(field, n))
                                            for n in ("modem_cells.csv", "modem5g_cells.csv")
                                            if os.path.exists(os.path.join(field, n))))
    except (OSError, ValueError):
        cells_age = None
    state = {"time": time.strftime("%H:%M:%S"), "df_mode": sup.df_mode, "sys": sys_stats,
             "jobs": jobs, "cells": merged_cells(field, since=sup.t0), "df": df, "logs": logs,
             "timings": _timings(sup), "results": _results(sup, sup.t0), "pcaps": _pcaps(field),
             "records": _records(field), "attempts": _attempts(sup),
             "recording": REC["on"], "rec_label": REC["label"], "rec_dir": os.path.basename(REC["dir"] or ""),
             "rec_rows": REC["rows"], "rec_pcaps": len(REC["pcaps"]), "rec_iq": len(REC["iq"]),
             "tools": TOOLS, "modem_on": any(sup.running(k) for k in ("modem", "modem2g", "modem5g")), "cells_age": cells_age, "hw": hw_present()}
    if REC["on"] and REC["dir"]:
        _record_snapshot(state, field)
    return state



def _wifi_mhz(band, ch):
    """Wi-Fi channel centre in MHz (2.4 / 5 / 6 GHz)."""
    if band == "2.4":
        return 2484 if ch == 14 else 2407 + 5 * ch
    if band == "6":
        return 5950 + 5 * ch
    return 5000 + 5 * ch



def _latest_wifi_bearing(path, mac):
    """The most recent MAC-gated Wi-Fi DF reading for this MAC from df.csv (target column 'AP <mac> (gated)')."""
    want = "ap %s" % mac.lower()
    for line in reversed(DB.tail(path, 3000)):
        f = line.split(",")
        if len(f) < 5 or want not in f[1].lower():
            continue
        try:
            return {"utc": f[0], "target": f[1], "bearing": float(f[3]), "conf": float(f[4]), "clone": False}
        except ValueError:
            continue
    return None



_RE_STREAM = re.compile(r"stream: ([\d.]+) Msps\s+buffer ([\d.]+) s\s+behind (\d+) ms\s+analysed (\d+)% of air time"
                        r"\s+skipped ([\d.]+) s\s+gaps (\d+) \((\d+) ms\)\s+block (\d+) ms decoded in (\S+) ms x (\d+) "
                        r"workers\s+bursts (\d+)\s+delay med (\S+) ms")



def _scanned_std(field, mac):
    """The standards column ("g/n/ax (Wi-Fi 6)" ...) of the newest wifi_aps.csv row for this BSSID, or ""."""
    std = ""
    try:
        with open(os.path.join(field, "wifi_aps.csv")) as fh:
            for r in csv.DictReader(fh):
                if (r.get("bssid") or "").lower() == mac:
                    std = r.get("standards") or std
    except OSError:
        pass
    return std



def _stream_stats(sup):
    """The newest 'stream:' line of the continuous Wi-Fi DF (df/blade.py --stream), as named figures."""
    for line in reversed(DB.tail(os.path.join(sup.logdir, "df.log"), 300)):
        if line.startswith("=== ") and " start: " in line:
            break                                    # only this run's lines (the log is appended run after run)
        m = _RE_STREAM.search(line)
        if m:
            g = m.groups()
            return {"msps": g[0], "buffer_s": g[1], "behind_ms": int(g[2]), "analysed_pct": int(g[3]),
                    "skipped_s": g[4], "gaps": int(g[5]), "gap_ms": int(g[6]), "block_ms": int(g[7]),
                    "decode_ms": g[8], "workers": int(g[9]), "bursts": int(g[10]), "delay_ms": g[11]}
    return None



def _wifi_bursts(path, mac, since, n=300):
    """The newest per-burst rows (df_bursts.csv) for this MAC from this session, newest first."""
    out = []
    for line in reversed(DB.tail(path, 2000)):
        f = line.strip().split(",")
        if len(f) < 15 or f[1] != mac:
            continue
        e = DB._epoch(f[0])
        if since is not None and (e is None or e < since - 1):
            break
        out.append({"t": f[0][11:], "t_full": f[0], "dphi": f[12], "kind": f[4], "frame": f[5], "mbps": f[6], "dur_us": f[8], "snr": f[9],
                    "bearing": f[10], "coh": f[11], "delay_ms": f[13]})
        if len(out) >= n:
            break
    return out

#!/usr/bin/env python3
"""Web control dashboard for the field rig - served by the mini PC, opened in a browser on the Mac over the
switch (no internet needed). One page to run everything and watch it:

  * turn each tool on/off: modem scan, LTE (4G), GSM (2G), 5G NR, Wi-Fi, and the direction finder;
  * see every cell the modem and the SDR find, and click one to direction-find it (manual choice), or let the
    modem's auto-pick drive the DF (AUTO);
  * watch the live bearing, confidence and clone flag;
  * read all the timing the tools print (decode ms, per-reading DF ms, stability);
  * watch the mini PC's CPU, memory, load, temperature and disk, and each running tool's own CPU;
  * start/stop recording the system stats to a CSV.

It does not do any radio or DSP itself - it launches the existing tools as separate processes (they already
write ~/field/*.csv and the pcap files) and reads what they write. So it is a control panel over the same tools
you run from the command line; the command line still works unchanged.

Run it on the mini PC (sudo, because the radio tools need it):

  sudo python3 webdash.py                     # then open http://<mini-pc-ip>:8000 on the Mac
  sudo python3 webdash.py --port 8080 --field ~/field

The tools are launched in their own process group so stopping one stops its whole tree. Each tool's output goes
to ~/field/dashboard_logs/<tool>.log.
"""
import argparse
import glob
import html
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common as C                                      # noqa: E402
import dashboard as DB                                  # noqa: E402  (reuse the file readers)

CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100


# ----------------------------------------------------------------------------- system + process stats (/proc)
_last_cpu = [None]


def _cpu_snapshot():
    with open("/proc/stat") as fh:
        vals = list(map(int, fh.readline().split()[1:]))
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle


def cpu_percent():
    try:
        total, idle = _cpu_snapshot()
    except OSError:
        return None
    if _last_cpu[0] is None:
        _last_cpu[0] = (total, idle)
        return None
    t0, i0 = _last_cpu[0]
    _last_cpu[0] = (total, idle)
    dt = total - t0
    return round(100.0 * (1 - (idle - i0) / dt), 1) if dt > 0 else None


def mem_mb():
    d = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, rest = line.partition(":")
                d[k] = int(rest.strip().split()[0])         # kB
    except OSError:
        return None, None
    total = d.get("MemTotal", 0)
    avail = d.get("MemAvailable", d.get("MemFree", 0))
    return round(total / 1024), round((total - avail) / 1024)


def cpu_temp():
    for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
        try:
            return round(int(open(z).read()) / 1000.0, 1)
        except (OSError, ValueError):
            continue
    return None


_proc_cpu = {}                                          # pid -> (jiffies, wallclock) for %CPU between polls


def proc_cpu(pid):
    try:
        with open("/proc/%d/stat" % pid) as fh:
            parts = fh.read().split()
        used = int(parts[13]) + int(parts[14])          # utime + stime (jiffies)
    except (OSError, ValueError, IndexError):
        _proc_cpu.pop(pid, None)
        return None
    now = time.time()
    prev = _proc_cpu.get(pid)
    _proc_cpu[pid] = (used, now)
    if not prev:
        return None
    u0, t0 = prev
    dt = now - t0
    return round(100.0 * (used - u0) / CLK / dt, 1) if dt > 0 else None


def blade_temp(cache=[0.0, None]):                      # noqa: B006  - slow call, cache for 10 s
    if time.time() - cache[0] < 10:
        return cache[1]
    cache[0] = time.time()
    try:
        out = subprocess.run(["bladeRF-cli", "-e", "print temperature"], capture_output=True, text=True,
                             timeout=4).stdout
        for tok in out.replace(",", " ").split():
            try:
                cache[1] = round(float(tok), 1)
                return cache[1]
            except ValueError:
                continue
    except (OSError, subprocess.SubprocessError):
        pass
    cache[1] = None
    return None


def _targets_to_flags(name, targets):
    """Turn what the user typed in a tool's box into that tool's command-line flags. Blank -> no flags (the
    tool's own default / all). Tolerant of spaces or commas. The shape of the values picks the flag:
      LTE   : 816.0 (a decimal) -> --freq-mhz ;  6400 (integer) -> --earfcn
      modem : >100 -> --earfcn (LTE carriers) ;  small integers -> --band
      GSM   : a lone 900/1800 -> --band ;  else -> --arfcn
      5G    : n78 / n1 ... -> --bands ;  a number -> --freq-mhz
      Wi-Fi : 2.4 / 5 / 6 -> --bands ;  else -> --channels"""
    toks = [t for t in re.split(r"[\s,]+", (targets or "").strip()) if t]
    if not toks:
        return []
    if name == "lte":
        return (["--freq-mhz"] if any("." in t for t in toks) else ["--earfcn"]) + toks
    if name == "modem":
        if all(t.isdigit() and int(t) > 100 for t in toks):
            return ["--earfcn"] + toks
        return ["--band"] + toks
    if name == "gsm":
        if len(toks) == 1 and toks[0] in ("900", "1800"):
            return ["--band", toks[0]]
        return ["--arfcn"] + toks
    if name == "nr":
        return (["--bands"] if any(t.lower().startswith("n") for t in toks) else ["--freq-mhz"]) + toks
    if name == "wifi":
        if all(t in ("2.4", "5", "6") for t in toks):
            return ["--bands"] + toks
        return ["--channels"] + toks
    return []


# --------------------------------------------------------------------------------------------- the supervisor
class Supervisor(object):
    """Starts and stops the field tools as child processes and tracks them. Each tool writes to ~/field as it
    does from the command line; we just launch it and read the files back."""

    def __init__(self, field, spacing):
        self.field = field
        self.spacing = spacing
        self.logdir = os.path.join(field, "dashboard_logs")
        os.makedirs(self.logdir, exist_ok=True)
        self.auto_target = os.path.join(field, "df_target.json")       # written by modem --pick
        self.manual_target = os.path.join(field, "df_target_manual.json")
        self.df_mode = "auto"                                          # "auto" or "manual"
        self.procs = {}                                                # name -> {proc, started, log}
        self.lock = threading.Lock()

    def df_target_path(self):
        return self.manual_target if self.df_mode == "manual" else self.auto_target

    def spec(self, name, targets=""):
        """The command for each tool, plus the carriers/bands/channels the user typed (blank = that tool's
        default/all). The radio tools run as given (sudo inherited); the modem writes the auto-pick handover; the
        DF follows whichever target file the current mode points at."""
        py = sys.executable
        flags = _targets_to_flags(name, targets)
        if name == "modem":
            # no inner sudo: the dashboard is already run with sudo, so children inherit root AND keep SUDO_USER,
            # which is what makes them write to the real user's ~/field (an inner sudo would send it to /root)
            return [py, "modem_scan.py", "--loop", "--pick"] + flags
        if name == "lte":
            return [py, "lte_decode.py", "--loop", "--timing"] + flags
        if name == "gsm":
            return [py, "gsm_arfcn_fast.py", "--passes", "0"] + (flags or ["--band", "900"])
        if name == "nr":
            return [py, "nr_decode.py", "--loop"] + flags
        if name == "wifi":
            return [py, "wifi_decode.py", "--loop"] + flags
        if name == "df":
            return [py, "df_blade.py", "--watch-target", self.df_target_path(), "--spacing", str(self.spacing),
                    "--secs", "0.5", "--average", "5", "--timing"]
        return None

    def start(self, name, targets=""):
        cmd = self.spec(name, targets)
        if cmd is None:
            return "unknown tool %s" % name
        with self.lock:
            if self.running(name):
                return "%s already running" % name
            logpath = os.path.join(self.logdir, "%s.log" % name)
            logf = open(logpath, "ab", buffering=0)
            logf.write(("\n=== %s  start: %s ===\n" % (C.utc_iso(), " ".join(cmd))).encode())
            env = dict(os.environ, LD_LIBRARY_PATH=os.environ.get("LD_LIBRARY_PATH", "/usr/local/lib"),
                       STATUS_LINES="1")
            try:
                proc = subprocess.Popen(cmd, cwd=HERE, stdout=logf, stderr=subprocess.STDOUT, env=env,
                                        start_new_session=True)
            except OSError as e:
                logf.close()
                return "could not start %s: %s" % (name, e)
            self.procs[name] = {"proc": proc, "started": time.time(), "log": logpath, "logf": logf}
            return "started %s" % name

    def stop(self, name):
        with self.lock:
            info = self.procs.get(name)
            if not info:
                return "%s not running" % name
            proc = info["proc"]
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)       # the whole process group (sudo + child)
            except (OSError, ProcessLookupError):
                pass
        for _ in range(20):
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        with self.lock:
            info = self.procs.pop(name, None)
            if info:
                try:
                    info["logf"].close()
                except OSError:
                    pass
        return "stopped %s" % name

    def running(self, name):
        info = self.procs.get(name)
        return bool(info and info["proc"].poll() is None)

    def status(self):
        out = {}
        for name in ("modem", "lte", "gsm", "nr", "wifi", "df"):
            info = self.procs.get(name)
            if info and info["proc"].poll() is None:
                out[name] = {"running": True, "uptime": round(time.time() - info["started"]),
                             "cpu": proc_cpu(info["proc"].pid), "pid": info["proc"].pid}
            else:
                out[name] = {"running": False, "uptime": 0, "cpu": None,
                             "exit": (info["proc"].poll() if info else None)}
        return out

    def set_manual_target(self, cell):
        """Write the manually chosen cell as the DF target and switch DF to follow the manual file."""
        import df_target
        shaped = {"pci": cell.get("pci"), "earfcn": cell.get("earfcn"), "mhz": None, "offset": None,
                  "timing_ms": None, "mib": None, "ports": None, "mib_hex": None, "sib1_hex": None,
                  "status": "manual", "band": None,
                  "ident": {"cell_id": cell.get("cell_id"), "operator": cell.get("operator")}}
        fp = df_target.fingerprint(shaped, source="webdash", radio="manual")
        with open(self.manual_target, "w") as fh:
            json.dump({"targets": [fp]}, fh, indent=1, default=str)
        self.df_mode = "manual"
        if self.running("df"):
            self.stop("df")
        return self.start("df")

    def set_auto(self):
        self.df_mode = "auto"
        if self.running("df"):
            self.stop("df")
            return self.start("df")
        return "DF idle (auto); start it to follow the modem's pick"

    def stop_all(self):
        for name in list(self.procs):
            self.stop(name)

    def clear_log(self, name=None):
        """Truncate one tool's output log (or all of them) so the live-output pane starts fresh. A running tool
        keeps writing to the same file, so new lines appear again straight away."""
        names = [name] if name else ("modem", "lte", "gsm", "nr", "wifi", "df")
        for n in names:
            p = os.path.join(self.logdir, "%s.log" % n)
            try:
                open(p, "wb").close()
            except OSError:
                pass
        return "cleared %s" % (name or "all output")


# --------------------------------------------------------------------------------------------- state assembly
def merged_cells(field):
    """Every LTE cell the modem heard plus the SDR-decoded flag, as rows for the table."""
    sdr = DB.sdr_cells(os.path.join(field, "lte_cells.csv"))
    modem = DB.modem_cells(os.path.join(field, "modem_cells.csv"))
    rows = []
    for m in modem:
        row = sdr.get((m["earfcn"], m["pci"]))
        rows.append({"earfcn": m["earfcn"], "pci": m["pci"], "operator": DB.operator_of(m["plmn"]),
                     "cell_id": m["cell_id"], "rsrp": m["level"], "rsrq": m["rsrq"],
                     "decoded": bool(row)})
    return rows


REC = {"on": False, "path": None}


def build_state(sup):
    field = sup.field
    tgt = DB.read_target(sup.df_target_path())
    sys_stats = {"cpu": cpu_percent(), "load": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                 "temp": cpu_temp(), "blade_temp": blade_temp()}
    total, used = mem_mb()
    sys_stats["mem_total"], sys_stats["mem_used"] = total, used
    try:
        du = shutil.disk_usage(field)
        sys_stats["disk_free_gb"] = round(du.free / 1e9, 1)
        sys_stats["disk_pct"] = round(100.0 * du.used / du.total)
    except OSError:
        pass
    df = None
    if tgt and tgt.get("earfcn") is not None and tgt.get("pci") is not None:
        b = DB.latest_bearing(os.path.join(field, "df.csv"), tgt["earfcn"], tgt["pci"])
        df = {"target": tgt, "bearing": b}
    logs = {}
    for n in ("df", "lte", "modem", "gsm", "nr", "wifi"):
        p = os.path.join(sup.logdir, "%s.log" % n)
        if os.path.exists(p):
            logs[n] = DB.tail(p, 16)
    state = {"time": time.strftime("%H:%M:%S"), "df_mode": sup.df_mode, "sys": sys_stats,
             "jobs": sup.status(), "cells": merged_cells(field), "df": df, "logs": logs,
             "timings": _timings(sup), "pcaps": _pcaps(field), "recording": REC["on"]}
    if REC["on"] and REC["path"]:
        _record_row(state)
    return state


_RE_DFT = re.compile(r"capture ([\d.]+) ms \+ acquire ([\d.]+) ms \+ bearing ([\d.]+) ms = "
                     r"([\d.]+) ms/reading \(chunk ([\d.]+) ms at ([\d.]+) Msps\)")
_RE_STAB = re.compile(r"stability \((\w+)\): up ([\d.]+) s\s+(\d+) readings \(([\d.]+)/s\)\s+acquired (\d+)x"
                      r"\s+not-seen (\d+)x\s+clone-flags (\d+)x\s+median confidence ([\d.n-]+)"
                      r"\s+median jitter \+-([\d.nan-]+) deg")
_RE_LTET = re.compile(r"timing: PCI (\S+) decode ([\d.]+) ms -> (.+)")


def _med(xs):
    xs = sorted(xs)
    n = len(xs)
    if not n:
        return None
    return xs[n // 2] if n % 2 else round((xs[n // 2 - 1] + xs[n // 2]) / 2.0, 1)


def _timings(sup, window=25):
    """Parse the timing/stability lines the tools already print (df_blade --timing, lte_decode --timing) into
    named figures Chris can read at a glance - last value plus median over the recent window - rather than
    leaving them buried in the raw log. Also derives the IQ/data-rate figures from the DF chunk size + sample
    rate (how much data each reading holds, and the stream rate for two coherent channels)."""
    out = {}
    # ---- direction finding: per-reading breakdown (capture + acquire + bearing = delay/reading) -------------
    dft = []
    for line in DB.tail(os.path.join(sup.logdir, "df.log"), 400):
        m = _RE_DFT.search(line)
        if m:
            cap, acq, bear, tot, chunk, msps = (float(x) for x in m.groups())
            dft.append((cap, acq, bear, tot, chunk, msps))
    if dft:
        recent = dft[-window:]
        last = dft[-1]
        caps = [r[0] for r in recent]
        bears = [r[2] for r in recent]
        tots = [r[3] for r in recent]
        chunk_ms, msps = last[4], last[5]
        chan = 2                                               # two coherent RX channels for DF
        bytes_per_s = msps * 1e6 * 8 * chan                    # cf32 = 8 bytes/complex sample, per channel
        held_mb = bytes_per_s * (chunk_ms / 1e3) / 1e6
        out["df"] = {
            "capture_last": round(last[0]), "capture_med": _med(caps),
            "acquire_last": round(last[1]),                    # CFO/sync; ~0 once acquired, one-off cost
            "bearing_last": round(last[2]), "bearing_med": _med(bears),   # the both-channel cross-corr match
            "total_last": round(last[3]), "total_med": _med(tots),        # delay per reading
            "rate_readings_s": round(1000.0 / _med(tots), 2) if _med(tots) else None,
            "chunk_ms": round(chunk_ms), "msps": msps,
            "held_mb": round(held_mb, 2), "stream_mb_s": round(bytes_per_s / 1e6, 1), "channels": chan,
            "samples_per_chunk": int(msps * 1e6 * (chunk_ms / 1e3)), "n": len(dft)}
    # ---- stability (the drive/walk summary line) -----------------------------------------------------------
    for line in reversed(DB.tail(os.path.join(sup.logdir, "df.log"), 400)):
        m = _RE_STAB.search(line)
        if m:
            g = m.groups()
            out["stability"] = {"kind": g[0], "up_s": round(float(g[1])), "readings": int(g[2]),
                                "rate": float(g[3]), "acquired": int(g[4]), "notseen": int(g[5]),
                                "clone": int(g[6]), "conf": g[7], "jitter": g[8]}
            break
    # ---- LTE decode time (identity + MIB + SIB1) -----------------------------------------------------------
    lte = []
    for line in DB.tail(os.path.join(sup.logdir, "lte.log"), 400):
        m = _RE_LTET.search(line)
        if m:
            lte.append((m.group(1), float(m.group(2)), m.group(3).strip()))
    if lte:
        recent = [r[1] for r in lte[-window:]]
        out["lte"] = {"pci": lte[-1][0], "decode_last": round(lte[-1][1]), "decode_med": _med(recent),
                      "result": lte[-1][2], "n": len(lte)}
    return out


def _pcaps(field):
    """The pcap files the tools have written, newest first, for the dashboard's file list."""
    out = []
    try:
        files = sorted(glob.glob(os.path.join(field, "pcap", "*.pcap*")), key=os.path.getmtime, reverse=True)
    except OSError:
        files = []
    for f in files[:14]:
        try:
            st = os.stat(f)
            out.append({"name": os.path.basename(f), "mb": round(st.st_size / 1e6, 2),
                        "age": round(time.time() - st.st_mtime)})
        except OSError:
            continue
    return out


def _record_row(state):
    s = state["sys"]
    new = not os.path.exists(REC["path"])
    try:
        with open(REC["path"], "a") as fh:
            if new:
                fh.write("utc,cpu_pct,load,mem_used_mb,mem_total_mb,temp_c,blade_temp_c,disk_free_gb\n")
            fh.write("%s,%s,%s,%s,%s,%s,%s,%s\n" % (C.utc_iso(), s.get("cpu"), s.get("load"), s.get("mem_used"),
                     s.get("mem_total"), s.get("temp"), s.get("blade_temp"), s.get("disk_free_gb")))
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------- the web layer
PAGE = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>FBS field dashboard</title><style>
:root{color-scheme:dark}body{margin:0;background:#0d1117;color:#e6edf3;font:14px/1.4 system-ui,Segoe UI,Roboto,sans-serif}
h1{font-size:18px;margin:0}header{padding:10px 16px;background:#161b22;border-bottom:1px solid #30363d;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
.wrap{padding:12px 16px;display:grid;gap:14px;grid-template-columns:1fr 1fr;max-width:1200px}
@media(max-width:800px){.wrap{grid-template-columns:1fr}}
.card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:12px}
.card h2{font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:#8b949e;margin:0 0 8px}
.bar{height:10px;background:#21262d;border-radius:5px;overflow:hidden;margin:3px 0 7px}
.bar>i{display:block;height:100%;background:#2f81f7}
.bar>i.hot{background:#f85149}.bar>i.warm{background:#d29922}
.stat{display:flex;justify-content:space-between;font-variant-numeric:tabular-nums}
button{font:inherit;color:#e6edf3;background:#21262d;border:1px solid #30363d;border-radius:6px;padding:5px 10px;cursor:pointer}
button:hover{border-color:#8b949e}button.on{background:#238636;border-color:#2ea043}button.df{padding:2px 8px;font-size:12px}
input{background:#0d1117;color:#e6edf3;border:1px solid #30363d;border-radius:6px;padding:4px 7px;font:inherit}
.jobrow{display:flex;gap:8px;align-items:center}.jobrow button{min-width:118px}.jobrow input{flex:1;min-width:150px}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}th,td{text-align:left;padding:3px 6px;border-bottom:1px solid #21262d;white-space:nowrap}
th{color:#8b949e;font-weight:600}.green{color:#3fb950}.grey{color:#8b949e}.yellow{color:#d29922}.red{color:#f85149}
.big{font-size:30px;font-weight:700;font-variant-numeric:tabular-nums}.dial{font-family:ui-monospace,monospace;color:#8b949e}
pre{margin:0;max-height:150px;overflow:auto;font:12px/1.35 ui-monospace,monospace;color:#8b949e;white-space:pre-wrap}
.jobs{display:flex;gap:8px;flex-wrap:wrap}.tgt{outline:2px solid #2f81f7}
small{color:#8b949e}.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.grid3{display:grid;gap:10px 18px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
.grid3 .tcard{background:#0d1117;border:1px solid #21262d;border-radius:6px;padding:8px 10px}
.grid3 .tcard h3{font-size:12px;margin:0 0 6px;color:#58a6ff;text-transform:uppercase;letter-spacing:.03em}
.grid3 .stat span:last-child{color:#e6edf3;font-weight:600}
</style></head><body>
<header><h1>FBS field dashboard</h1><span id=clock class=grey></span>
<span class=row>DF source: <b id=dfmode></b> <button onclick="ctl('auto')">back to AUTO</button></span>
<span class=row>spacing <input id=sp size=4 value="0.18"> m</span>
<span class=row><button id=recbtn onclick="rec()">start recording stats</button></span>
<span class=row><button onclick="ctl('stop_all')" style="background:#6e1414;border-color:#f85149">■ STOP ALL</button></span>
</header>
<div class=wrap>
 <div class=card><h2>Tools</h2><div class=jobs id=jobs></div><small>type carriers/bands/channels in the box (blank = all), then click to start. Modem and the SDR tools are independent - start one or both. Radio tools need sudo (run this dashboard with sudo).</small></div>
 <div class=card><h2>Mini PC</h2><div id=sys></div></div>
 <div class=card style="grid-column:1/-1"><h2>Timings &amp; IQ (measured, live)</h2><div id=timings class=grid3>waiting for the DF / LTE tools to run...</div>
   <small>last = the most recent reading; med = median over the recent window. These are measured on this mini PC, not assumptions.</small></div>
 <div class=card style="grid-column:1/-1"><h2>Direction finding</h2><div id=df>no target</div></div>
 <div class=card style="grid-column:1/-1"><h2>Cells (modem + SDR) - click DF to point the blade</h2>
   <table><thead><tr><th>EARFCN<th>PCI<th>Operator<th>Cell ID<th>RSRP<th>RSRQ<th>SDR<th></tr></thead><tbody id=cells></tbody></table></div>
 <div class=card style="grid-column:1/-1"><h2>Live output (raw, all timing lines)</h2>
   <div class=row style="margin-bottom:8px"><div id=logtabs class=jobs style="flex:1;flex-direction:row;flex-wrap:wrap"></div>
     <button onclick="ctl('clear',LOGTAB)">clear this</button><button onclick="ctl('clear')">clear all</button></div><pre id=logview></pre></div>
 <div class=card style="grid-column:1/-1"><h2>pcap files (~/field/pcap)</h2><div id=pcaps></div></div>
</div>
<script>
const JOBS={modem:["Modem scan","EARFCNs e.g. 6400 6175, or bands 20 3 — blank = all"],
 lte:["LTE 4G","EARFCNs e.g. 6400 6175, or 816.0 for MHz — blank = all"],
 gsm:["GSM 2G","band 900 or 1800, or ARFCNs 13 22 — blank = 900"],
 nr:["5G NR","bands n78 n1 n3, or 3549.12 for MHz — blank = UK bands"],
 wifi:["Wi-Fi","channels 1 6 11, or bands 2.4 5 — blank = all"],
 df:["Direction find",""]};
const TARGETS={};
let lastJobsSig="";
let LOGTAB="df";
function bar(pct,hot){let c=pct>85?"hot":pct>65?"warm":"";return `<div class=bar><i class="${c}" style="width:${Math.max(0,Math.min(100,pct||0))}%"></i></div>`}
function ctl(action,job){fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({action,job,targets:TARGETS[job]||'',spacing:parseFloat(document.getElementById('sp').value)||0.18})}).then(r=>r.json()).then(load)}
function buildJobs(s){let h='';for(const k in JOBS){let st=s.jobs[k]||{},on=st.running,nm=JOBS[k][0],ph=JOBS[k][1];
  h+=`<div class=jobrow><button class="${on?'on':''}" onclick="ctl('${on?'stop':'start'}','${k}')">${on?'■ stop '+nm:'▶ '+nm}</button>`;
  if(ph)h+=`<input id=in_${k} placeholder="${ph}" value="${(TARGETS[k]||'').replace(/"/g,'')}" oninput="TARGETS['${k}']=this.value">`;
  h+=`<small id=st_${k}></small></div>`}
  document.getElementById('jobs').innerHTML=h}
function renderJobs(s){let sig=Object.keys(JOBS).map(k=>s.jobs[k]&&s.jobs[k].running?'1':'0').join('');
  if(sig!==lastJobsSig){lastJobsSig=sig;buildJobs(s)}
  for(const k in JOBS){let st=s.jobs[k]||{},el=document.getElementById('st_'+k);
    if(el)el.textContent=st.running?`${st.uptime}s${st.cpu!=null?' '+st.cpu+'%':''}`:''}}
function dfcell(e,p,op,cid){fetch('/api/target',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({earfcn:e,pci:p,operator:op,cell_id:cid,spacing:parseFloat(document.getElementById('sp').value)||0.18})}).then(r=>r.json()).then(load)}
function rec(){fetch('/api/record',{method:'POST'}).then(r=>r.json()).then(load)}
function dial(deg){let w=31,i=Math.max(0,Math.min(w-1,Math.round((deg+90)/180*(w-1))));return '['+'-'.repeat(i)+'|'+'-'.repeat(w-1-i)+']'}
function st(l,v){return `<div class=stat><span>${l}</span><span>${v}</span></div>`}
function renderTimings(t){t=t||{};let d=t.df,l=t.lte,s=t.stability,cards='';
 if(d){cards+=`<div class=tcard><h3>Direction find — per reading</h3>`+
   st('capture IQ (both ch)',`${d.capture_last} ms <small class=grey>med ${d.capture_med}</small>`)+
   st('acquire (CFO/sync, one-off)',`${d.acquire_last} ms`)+
   st('bearing match (cross-corr)',`${d.bearing_last} ms <small class=grey>med ${d.bearing_med}</small>`)+
   st('<b>total = delay/reading</b>',`<b>${d.total_last} ms</b> <small class=grey>med ${d.total_med}</small>`)+
   st('throughput',`${d.rate_readings_s!=null?d.rate_readings_s+' readings/s':'-'}`)+
   `<small class=grey>n=${d.n} readings logged</small></div>`;
  cards+=`<div class=tcard><h3>IQ / data held</h3>`+
   st('chunk length',`${d.chunk_ms} ms`)+
   st('sample rate',`${d.msps} Msps`)+
   st('samples / chunk / ch',`${d.samples_per_chunk.toLocaleString()}`)+
   st('held per reading',`${d.held_mb} MB <small class=grey>(${d.channels} ch, cf32)</small>`)+
   st('stream rate',`${d.stream_mb_s} MB/s`)+
   `<small class=grey>one 0.5 s chunk per reading — no ring buffer needed (measured)</small></div>`}
 if(l){cards+=`<div class=tcard><h3>LTE decode (ID+MIB+SIB1)</h3>`+
   st('last decode',`${l.decode_last} ms`)+
   st('median decode',`${l.decode_med} ms`)+
   st('last PCI',`${l.pci}`)+
   st('got',`${l.result}`)+
   `<small class=grey>n=${l.n} decodes</small></div>`}
 if(s){cards+=`<div class=tcard><h3>Stability (${s.kind})</h3>`+
   st('up',`${s.up_s} s`)+
   st('readings',`${s.readings} (${s.rate}/s)`)+
   st('acquired / not-seen',`${s.acquired}× / ${s.notseen}×`)+
   st('clone flags',`${s.clone}×`)+
   st('median confidence',`${s.conf}`)+
   st('median jitter',`±${s.jitter}°`)+`</div>`}
 document.getElementById('timings').innerHTML=cards||'<small class=grey>waiting for the DF / LTE tools to run (start them with --timing, which the dashboard does automatically)...</small>'}
function load(s){if(!s||!s.sys){return}
 document.getElementById('clock').textContent=s.time;
 document.getElementById('dfmode').textContent=s.df_mode.toUpperCase();
 document.getElementById('recbtn').textContent=s.recording?'stop recording stats':'start recording stats';
 document.getElementById('recbtn').className=s.recording?'on':'';
 renderJobs(s);
 let sy=s.sys,h='';
 h+=`<div class=stat><span>CPU</span><span>${sy.cpu!=null?sy.cpu+'%':'-'}</span></div>`+bar(sy.cpu);
 let mp=sy.mem_total?100*sy.mem_used/sy.mem_total:0;
 h+=`<div class=stat><span>Memory</span><span>${sy.mem_used||'-'} / ${sy.mem_total||'-'} MB</span></div>`+bar(mp);
 h+=`<div class=stat><span>Load (1m)</span><span>${sy.load!=null?sy.load:'-'}</span></div>`;
 h+=`<div class=stat><span>CPU temp</span><span>${sy.temp!=null?sy.temp+' °C':'-'}</span></div>`;
 h+=`<div class=stat><span>Blade temp</span><span>${sy.blade_temp!=null?sy.blade_temp+' °C':'-'}</span></div>`;
 h+=`<div class=stat><span>Disk free</span><span>${sy.disk_free_gb!=null?sy.disk_free_gb+' GB':'-'}</span></div>`;
 document.getElementById('sys').innerHTML=h;
 let d=s.df,dh='no target - start the modem (--pick) or click a cell below';
 if(d&&d.target){let t=d.target,b=d.bearing;
   dh=`<div class=row><b>EARFCN ${t.earfcn} PCI ${t.pci}</b> ${t.operator||''} ${t.cell_id!=null?'Cell ID '+t.cell_id:''}</div>`;
   if(b){let col=b.conf>0.6?'green':b.conf>0.3?'yellow':'grey';
     dh+=`<div class=row><span class="big ${col}">${b.bearing.toFixed(1)}°</span><span class=dial>${dial(b.bearing)}</span><span>confidence <b class="${col}">${b.conf.toFixed(2)}</b></span></div>`;
     if(b.clone)dh+=`<div class=red><b>PCI seen from more than one direction - possible clone / fake cell</b></div>`}
   else dh+=`<div class=grey>waiting for a bearing (start Direction find)</div>`}
 document.getElementById('df').innerHTML=dh;
 renderTimings(s.timings);
 let c='';for(const r of s.cells){let t=s.df&&s.df.target&&s.df.target.earfcn==r.earfcn&&s.df.target.pci==r.pci;
   c+=`<tr class="${t?'tgt':''}"><td>${r.earfcn}<td>${r.pci}<td>${r.operator||''}<td>${r.cell_id!=null?r.cell_id:'-'}<td>${r.rsrp}<td>${r.rsrq}`+
      `<td class="${r.decoded?'green':'grey'}">${r.decoded?'decoded':'-'}`+
      `<td><button class=df onclick="dfcell(${r.earfcn},${r.pci},'${(r.operator||'').replace(/'/g,'')}',${r.cell_id!=null?r.cell_id:'null'})">DF</button></tr>`}
 document.getElementById('cells').innerHTML=c||'<tr><td colspan=8 class=grey>no cells yet - start the modem scan</td></tr>';
 let logs=s.logs||{},tabs=Object.keys(logs);
 if(!tabs.includes(LOGTAB))LOGTAB=tabs[0]||'df';
 document.getElementById('logtabs').innerHTML=tabs.map(t=>`<button class="${t===LOGTAB?'on':''}" onclick="LOGTAB='${t}';poll()">${JOBS[t]?JOBS[t][0]:t}</button>`).join('')||'<small class=grey>start a tool to see its live output</small>';
 document.getElementById('logview').textContent=(logs[LOGTAB]||[]).join('\\n')||'(no output yet)';
 let pc=s.pcaps||[];
 document.getElementById('pcaps').innerHTML=pc.length?pc.map(f=>`<div class=stat><span>${f.name}</span><span>${f.mb} MB · ${f.age}s ago</span></div>`).join(''):'<small class=grey>none yet</small>';
}
function poll(){fetch('/api/state').then(r=>r.json()).then(load).catch(()=>{})}
setInterval(poll,1000);poll();
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    sup = None                                           # set in main()

    def log_message(self, *a):                           # quiet
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if self.path.startswith("/api/state"):
            return self._send(200, json.dumps(build_state(self.sup)))
        self._send(404, "{}")

    def do_POST(self):
        b = self._body()
        if self.path == "/api/control":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            action, job = b.get("action"), b.get("job")
            if action == "auto":
                msg = self.sup.set_auto()
            elif action == "start":
                msg = self.sup.start(job, b.get("targets", ""))
            elif action == "stop":
                msg = self.sup.stop(job)
            elif action == "stop_all":
                self.sup.stop_all()
                msg = "stopped all tools"
            elif action == "clear":
                msg = self.sup.clear_log(job or None)
            else:
                msg = "unknown action"
            return self._send(200, json.dumps({"msg": msg}))
        if self.path == "/api/target":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            msg = self.sup.set_manual_target(b)
            return self._send(200, json.dumps({"msg": msg}))
        if self.path == "/api/record":
            REC["on"] = not REC["on"]
            if REC["on"]:
                REC["path"] = os.path.join(self.sup.field, "dashboard_stats.csv")
            return self._send(200, json.dumps({"recording": REC["on"], "path": REC["path"]}))
        self._send(404, "{}")


def main():
    ap = argparse.ArgumentParser(description="Web control dashboard for the field rig.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--port", type=int, default=8000, help="port to serve on (default 8000)")
    ap.add_argument("--bind", default="0.0.0.0", help="address to bind (default all interfaces)")
    ap.add_argument("--field", default=None, help="the ~/field folder the tools write to")
    ap.add_argument("--spacing", type=float, default=0.18, help="antenna spacing for DF in metres (default 0.18)")
    args = ap.parse_args()
    field = os.path.expanduser(args.field) if args.field else C.field_dir()
    os.makedirs(field, exist_ok=True)
    sup = Supervisor(field, args.spacing)
    Handler.sup = sup
    srv = ThreadingHTTPServer((args.bind, args.port), Handler)
    ips = []
    try:
        import socket
        ips = [socket.gethostbyname(socket.gethostname())]
    except OSError:
        pass
    C.info("field dashboard on http://%s:%d  (open it on the Mac; e.g. http://%s:%d)"
           % (args.bind, args.port, ips[0] if ips else "<mini-pc-ip>", args.port))
    C.info("reading %s   -   Ctrl-C to stop (also stops any tools it started)" % field)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        C.info("stopping tools...")
        sup.stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())

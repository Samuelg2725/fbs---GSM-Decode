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
import csv
import glob
import html
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common as C                                      # noqa: E402
import dashboard as DB                                  # noqa: E402  (reuse the file readers)
import webapi as W                                      # noqa: E402  (the new page's API sections)



class _ThisModule(object):
    """webapi reads this module's live globals through this (webdash runs as __main__ or under another name)."""

    def __getattr__(self, k):
        try:
            return globals()[k]
        except KeyError:
            raise AttributeError(k)


W.WD = _ThisModule()
WEB = os.path.join(HERE, "web")
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
                ".ico": "image/x-icon", ".json": "application/json"}

FIELD_DIR = None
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


def _read_int(path):
    try:
        return int(open(path).read().strip())
    except (OSError, ValueError):
        return None


def cpu_temp():
    """Package temperature of the mini PC's CPU. Tries hwmon first (Intel coretemp / AMD k10temp expose it there,
    where many boxes have no /sys/class/thermal zone at all), then falls back to thermal_zone, preferring a CPU
    zone over an ambient one. Returns °C or None."""
    # hwmon: pick the CPU chip, then its "Package id 0" / "Tctl" / "Tdie" input if labelled, else the first input.
    for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            name = open(os.path.join(hw, "name")).read().strip().lower()
        except OSError:
            continue
        if name not in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu", "acpitz", "x86_pkg_temp"):
            continue
        inputs = sorted(glob.glob(os.path.join(hw, "temp*_input")))
        pick = None
        for ti in inputs:
            try:
                lbl = open(ti.replace("_input", "_label")).read().strip().lower()
            except OSError:
                lbl = ""
            if any(k in lbl for k in ("package", "tctl", "tdie")):
                pick = ti
                break
        pick = pick or (inputs[0] if inputs else None)
        v = _read_int(pick) if pick else None
        if v is not None:
            return round(v / 1000.0, 1)
    # thermal_zone fallback, CPU/package zones first
    zones = sorted(glob.glob("/sys/class/thermal/thermal_zone*"))

    def is_cpu(z):
        try:
            t = open(os.path.join(z, "type")).read().strip().lower()
        except OSError:
            t = ""
        return any(k in t for k in ("x86_pkg", "cpu", "coretemp", "soc", "tctl"))

    for z in sorted(zones, key=lambda z: 0 if is_cpu(z) else 1):
        v = _read_int(os.path.join(z, "temp"))
        if v is not None:
            return round(v / 1000.0, 1)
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


def blade_temp(probe=True, cache=[0.0, None, 0.0]):     # noqa: B006  [last_probe, value, value_time]
    """BladeRF RFIC/FPGA temperature in °C. bladeRF-cli opens the device exclusively, so it can only be read when
    nothing else is using the blade; while a scan or Direction find holds it we return the last reading if it is
    still recent, else None. Probing is capped to once per 10 s. Needs libbladeRF on LD_LIBRARY_PATH (the earlier
    version left it off, so bladeRF-cli could not load its library and the field always read '-')."""
    if not probe:
        return cache[1] if time.time() - cache[2] < 90 else None
    if time.time() - cache[0] < 10:
        return cache[1]
    cache[0] = time.time()
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = "/usr/local/lib" + (
        ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    try:
        out = subprocess.run(["bladeRF-cli", "-e", "print temperature"], capture_output=True, text=True,
                             timeout=4, env=env).stdout
        for tok in out.replace(",", " ").split():
            try:
                v = float(tok)
            except ValueError:
                continue
            if -20.0 <= v <= 120.0:                     # a real temperature, not a serial number in the banner
                cache[1], cache[2] = round(v, 1), time.time()
                return cache[1]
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
      3G    : I / VIII -> --bands ;  a number -> --uarfcn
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
    if name == "umts":
        # 3G: roman band names (I, VIII) -> --bands ; numbers -> --uarfcn
        bands = [t.upper() for t in toks if t.upper().strip("IVX") == ""]
        nums = [t for t in toks if t.isdigit()]
        return ((["--bands"] + bands) if bands else []) + ((["--uarfcn"] + nums) if nums else [])
    if name == "nr":
        return (["--bands"] if any(t.lower().startswith("n") for t in toks) else ["--freq-mhz"]) + toks
    if name == "wifi":
        if all(t in ("2.4", "5", "6") for t in toks):
            return ["--bands"] + toks
        return ["--channels"] + toks
    if name == "nrtrack":
        # 5G track: NR-ARFCNs (628032), SSB MHz (3420.48), or NR-ARFCN:PCI (628032:32) to follow a PCI from the start
        arf, mhz, pcis = [], [], []
        for t in toks:
            a, _sep, p = t.partition(":")
            if p.isdigit():
                pcis.append(p)
            if "." in a:
                mhz.append(a)
            elif a.isdigit():
                arf.append(a)
        return ((["--nr-arfcn"] + arf) if arf else []) + ((["--freq-mhz"] + mhz) if mhz else []) + (
            (["--pci"] + list(dict.fromkeys(pcis))) if pcis else [])
    if name == "wifi_watch":
        # numbers = channel(s); any other words = the network name (SSID, spaces allowed); both, either or none
        chans = [t for t in toks if t.isdigit()]
        words = [t for t in re.split(r"\s+", (targets or "").strip()) if t and not t.strip(",").isdigit()]
        out = ["--channel"] + chans if chans else []
        if words:
            out += ["--ssid", " ".join(words).strip(",")]
        return out
    if name == "cells":
        return ["--cells"] + toks                          # EARFCN:PCI,PCI tokens, passed through
    if name == "synctgt":
        # Sync check: a box that takes whole carriers or exact cells, 4G or 2G.
        #   6300          -> --earfcn 6300      (whole 4G carrier: every cell on it)
        #   6300:21,94    -> --cells 6300:21,94 (exact 4G cells - the comma PCIs stay together)
        #   g13  or  a13  -> --arfcn 13         (a 2G GSM channel; the g/a prefix marks 2G)
        # Split on whitespace only so a cell spec keeps its "PCI,PCI" list intact.
        cells, earfcns, arfcns = [], [], []
        for t in re.split(r"\s+", (targets or "").strip()):
            if not t:
                continue
            if ":" in t:
                cells.append(t)                                # EARFCN:PCI or EARFCN:PCI,PCI, passed through
            elif t and t[0] in "gGaA" and t[1:].isdigit():
                arfcns.append(t[1:])
            else:
                for part in t.split(","):                      # bare numbers may be comma-joined EARFCNs
                    if part.isdigit():
                        earfcns.append(part)
        out = []
        if cells:
            out += ["--cells"] + cells
        if earfcns:
            out += ["--earfcn"] + earfcns
        if arfcns:
            out += ["--arfcn"] + arfcns
        return out
    if name == "mixed":
        # Compare 2G+4G: a box that mixes specific 4G carriers and specific 2G channels, both swept every loop.
        #   6300 6400     -> --earfcn 6300 6400   (4G carriers)
        #   g13 a975      -> --arfcn 13 975        (2G channels; the g/a prefix marks 2G)
        earfcns, arfcns = [], []
        for t in toks:
            if t and t[0] in "gGaA" and t[1:].isdigit():
                arfcns.append(t[1:])
            elif t.isdigit():
                earfcns.append(t)
        out = []
        if earfcns:
            out += ["--earfcn"] + earfcns
        if arfcns:
            out += ["--arfcn"] + arfcns
        return out
    if name == "earfcn":
        return ["--earfcn"] + toks                          # compare 4G/both: specific LTE carriers to sweep
    if name == "arfcn":
        return ["--arfcn"] + toks                           # compare 2G: specific GSM channels to sweep
    return []


# ----------------------------------------------------------------------------------------- the tool registry
# One source of truth for every tool the dashboard can run and the options it exposes, grouped the way the page
# shows them. "family" picks how the target box is turned into flags (see _targets_to_flags); "base" is the
# command before target/option flags; "opts" are the extra controls:
#   check : a tick box - when ticked, "flag" (and "value" if given) is added
#   num   : a number box - when filled, [flag, value] is added
#   text  : a text box   - when filled, [flag, value] is added
# "need_target" tools refuse to start with an empty box. "cont" marks the ones that run until stopped.
TOOLS = [
 # ---- scan: keep running, find everything -------------------------------------------------------------------
 {"k": "modem", "desc": "Calyx modem lists the 4G cells around you (and picks the strongest for DF).", "label": "Modem scan", "group": "Find - scan for everything around you", "family": "modem",
  "base": ["modem_scan.py", "--loop", "--pick"], "cont": True, "sdr": False,
  "target": "EARFCNs e.g. 6400 6175, or bands 20 3  -  blank = all LTE",
  "opts": [{"k": "rat_all", "label": "+2G (4G&2G)", "type": "check", "flag": "--rat", "value": "all"},
           {"k": "rat_gsm", "label": "2G only", "type": "check", "flag": "--rat", "value": "gsm"}]},
 {"k": "modem2g", "desc": "Second Calyx modem lists the 2G cells.", "label": "Modem 2G scan", "group": "Find - scan for everything around you", "family": "none",
  "base": ["modem_scan.py", "--loop", "--rat", "gsm"], "cont": True, "sdr": False, "target": None, "opts": []},
 {"k": "modem5g", "desc": "Quectel modem lists 5G cells (and 4G if ticked).", "label": "Modem 5G scan", "group": "Find - scan for everything around you", "family": "none",
  "base": ["quectel_scan.py", "--loop"], "cont": True, "sdr": False, "target": None,
  "opts": [{"k": "uk", "label": "UK bands only (faster)", "type": "check", "flag": "--uk"},
           {"k": "both", "label": "+4G", "type": "check", "flag": "--rat", "value": "both"}]},
 {"k": "lte", "desc": "SDR decodes 4G cells itself: operator, cell ID, bandwidth.", "label": "LTE 4G", "group": "Find - scan for everything around you", "family": "lte",
  "base": ["lte_decode.py", "--loop", "--timing"], "cont": True, "sdr": True, "dflt": ["--uk"],
  "target": "EARFCNs 6400 6175, or 816.0 for MHz  -  blank = all UK",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "neighbours", "label": "neighbours", "type": "check", "flag": "--neighbours"},
           {"k": "nocancel", "label": "no-cancel", "type": "check", "flag": "--no-cancel"},
           {"k": "secs", "label": "secs", "type": "num", "flag": "--secs"}]},
 {"k": "gsm", "desc": "SDR decodes 2G cells itself: BSIC, operator, cell ID.", "label": "GSM 2G", "group": "Find - scan for everything around you", "family": "gsm",
  "base": ["gsm_arfcn_fast.py", "--passes", "0", "--timing"], "cont": True, "sdr": True, "dflt": ["--band", "900"],
  "target": "band 900 or 1800, or ARFCNs 13 22  -  blank = 900",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "__gsm_dual"}]},
 {"k": "umts", "desc": "SDR decodes 3G cells itself: PSC, operator, LAC, cell ID.", "label": "UMTS 3G", "group": "Find - scan for everything around you", "family": "umts",
  "base": ["umts_decode.py", "--loop"], "cont": True, "sdr": True,
  "target": "UARFCNs 10737 2950, or bands I VIII  -  blank = I VIII",
  "opts": [{"k": "nosib", "label": "no SIB decode", "type": "check", "flag": "--no-sib"},
           {"k": "secs", "label": "SIB secs", "type": "num", "flag": "--sib-secs"}]},
 {"k": "nr", "desc": "SDR finds 5G sync blocks: PCI and beams.", "label": "5G NR", "group": "Find - scan for everything around you", "family": "nr",
  "base": ["nr_decode.py", "--loop", "--timing"], "cont": True, "sdr": True,
  "target": "bands n78 n1 n3, or 3549.12 for MHz  -  blank = UK bands",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "raster", "label": "raster-only", "type": "check", "flag": "--raster-only"}]},
 {"k": "wifi", "desc": "SDR lists Wi-Fi access points and their channels.", "label": "Wi-Fi APs", "group": "Find - scan for everything around you", "family": "wifi",
  "base": ["wifi_decode.py", "--loop", "--timing"], "cont": True, "sdr": True,
  "target": "channels 1 6 11, or bands 2.4 5  -  blank = all",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 # ---- camp on ONE target continuously (the base for direction finding) --------------------------------------
 {"k": "lte_track", "desc": "Stays on one or more 4G EARFCNs: quick check of the known cells each cycle (~0.4 s), full search for new ones every 10. Decode only - no bearing (use Direction find for that).", "label": "LTE track carrier", "group": "Track - stay on one target",
  "family": "lte", "base": ["lte_track.py"], "cont": True, "sdr": True, "need_target": True,
  "target": "EARFCNs e.g. 6400 6300 - one or more (required)",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "saveiq", "label": "save all IQ", "type": "check", "flag": "--save-iq", "value": "all"}]},
 {"k": "gsm_track", "desc": "Stays on one or more 2G ARFCNs: one = decodes it nonstop; several = visits each in turn, a quick sync check each visit and a full Cell ID decode every 10.", "label": "GSM track cell", "group": "Track - stay on one target",
  "family": "gsm", "base": ["gsm_arfcn_fast.py", "--track"], "cont": True, "sdr": True, "need_target": True,
  "target": "ARFCNs e.g. 13 22 975 - one or more (required)",
  "opts": [{"k": "full_every", "label": "full decode every N", "type": "num", "flag": "--full-every"}]},
 {"k": "nr_track", "desc": "Stays on one or more 5G SSB frequencies: quick PCI check each cycle (~0.2 s) with beams and SNR, full decode every 10. Decode only - no bearing.", "label": "5G track", "group": "Track - stay on one target",
  "family": "nrtrack", "base": ["nr_track.py"], "cont": True, "sdr": True, "need_target": True,
  "target": "NR-ARFCNs e.g. 628032, or 628032:32 to follow PCI 32 straight away (required)",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "full_every", "label": "full every N", "type": "num", "flag": "--full-every"}]},
 {"k": "wifi_watch", "desc": "Lists every device talking: give channel(s), a network name, both, or neither (= hop every channel). Channels 1-14 are 2.4 GHz, higher are 5 GHz.", "label": "Wi-Fi watch", "group": "Track - stay on one target",
  "family": "wifi_watch", "base": ["wifi_watch.py"], "cont": True, "sdr": True,
  "target": "channel(s) e.g. 6 36, and/or network name e.g. HomeNet  -  blank = every channel",
  "opts": [{"k": "band6", "label": "6 GHz", "type": "check", "flag": "--band", "value": "6"},
           {"k": "bssid", "label": "BSSID", "type": "text", "flag": "--bssid"}]},
 # ---- modem + SDR together ----------------------------------------------------------------------------------
 {"k": "compare", "desc": "Modem and SDR scan the same 4G channels - shows what each one saw.", "label": "Compare 4G (modem+SDR)", "group": "Check - modem and SDR side by side", "family": "earfcn",
  "base": ["compare_scan.py", "--rat", "lte", "--loop"], "cont": True, "sdr": True,
  "target": "EARFCNs e.g. 6300 6400  -  blank = UK list + what the modem heard",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 {"k": "compare_gsm", "desc": "Same, for 2G.", "label": "Compare 2G (modem+SDR)", "group": "Check - modem and SDR side by side", "family": "arfcn",
  "base": ["compare_scan.py", "--rat", "gsm", "--loop"], "cont": True, "sdr": True,
  "target": "ARFCNs e.g. 13 22 975  -  blank = what the modem heard, else band 900", "opts": []},
 {"k": "compare_both", "desc": "Same, for 2G and 4G together.", "label": "Compare 2G+4G (modem+SDR)", "group": "Check - modem and SDR side by side", "family": "mixed",
  "base": ["compare_scan.py", "--rat", "both", "--loop"], "cont": True, "sdr": True,
  "target": "mix 4G + 2G, e.g. 6300 6400 g13 g975  -  blank = UK 4G list + what the modem heard on 2G",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 {"k": "sync", "desc": "Checks the modem's cell and the SDR's cell are really the same tower.", "label": "Sync check (same cell)", "group": "Check - modem and SDR side by side", "family": "synctgt",
  "base": ["sync_check.py"], "cont": False, "sdr": True, "need_target": True,
  "target": "EARFCN 6300, cell 6300:21, or 2G g13  (required)",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 {"k": "modem_timing", "desc": "Times how fast the modems scan each band.", "label": "Modem timing (2G+4G)", "group": "Check - modem and SDR side by side", "family": "none",
  "base": ["modem_timing.py"], "cont": True, "sdr": False, "target": None,
  "opts": [{"k": "perband", "label": "per-band", "type": "check", "flag": "--per-band"}]},
 # ---- neighbours & signal -----------------------------------------------------------------------------------
 {"k": "gsm_neigh", "desc": "Reads a 2G cell's neighbour list.", "label": "GSM neighbours", "group": "Extras", "family": "gsm",
  "base": ["gsm_neigh.py"], "cont": False, "sdr": True, "need_target": True,
  "target": "one ARFCN e.g. 13  (required)",
  "opts": [{"k": "follow", "label": "follow", "type": "check", "flag": "--follow"}]},
 {"k": "spectrum", "desc": "Quick look at signal levels across the bands.", "label": "Spectrum check", "group": "Extras", "family": "none",
  "base": ["spectrum_check.py"], "cont": False, "sdr": True, "target": None, "opts": []},
]
TOOLBYK = {t["k"]: t for t in TOOLS}


def build_cmd(sup, name, targets="", opts=None):
    """Build a tool's full command from the registry: base + target flags + the option controls the user set.
    Returns (cmd, error). DF is handled separately (it follows the target file), so it is not in TOOLS."""
    opts = opts or {}
    spec = TOOLBYK.get(name)
    if not spec:
        return None, "unknown tool %s" % name
    tgt_flags = _targets_to_flags(spec["family"], targets) if spec.get("target") else []
    if spec.get("need_target") and not tgt_flags:
        return None, "%s needs a target in its box" % spec["label"]
    base = list(spec["base"])
    # gsm "both antennas" is a different script
    if any(o.get("flag") == "__gsm_dual" and opts.get(o["k"]) for o in spec["opts"]):
        base = ["gsm_dual.py"] + base[1:]
    extra = []
    for o in spec["opts"]:
        v = opts.get(o["k"])
        if o["flag"] == "__gsm_dual":
            continue
        if o["type"] == "check":
            if v:
                extra += [o["flag"]] + ([o["value"]] if o.get("value") else [])
        elif v not in (None, "", False):
            extra += [o["flag"], str(v)]
    cmd = [sys.executable] + base + tgt_flags + extra
    dflt = spec.get("dflt")
    if not tgt_flags:                                    # outside the UK the defaults come from the region setting
        dflt, err = W.region_default(sup, name, dflt)
        if err:
            return None, err
    if not tgt_flags and dflt and not any(f in extra for f in dflt):
        cmd += dflt
    if name == "gsm" and "--csv" not in cmd:                 # gsm has no default CSV; point it at ~/field so the
        cmd += ["--csv", os.path.join(sup.field, "gsm_cells.csv")]   # dashboard can show its results table
    return cmd, None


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
        self.df_mode = "auto"                                          # "auto", "manual" (a cell), "freq" or "wifi"
        self.freq_target = None                                        # 2G/3G/5G cell: {"tech","chan","id",...}
        self.wifi_target = None                                        # {"mac", "channel", "band", "ssid"}
        self.procs = {}                                                # name -> {proc, started, log}
        self.lock = threading.Lock()
        self.t0 = time.time()                                          # session start - older SDR decodes don't count
        self.df_opts = None

    def df_target_path(self):
        return self.manual_target if self.df_mode == "manual" else self.auto_target

    def spec(self, name, targets="", opts=None):
        """The command for each tool. DF follows the current target file; everything else is built from the tool
        registry (base + the target box + the option tick boxes). Returns (cmd, error)."""
        if name == "df" and self.df_mode == "wifi" and self.wifi_target:
            # MAC-gated Wi-Fi DF: decode the channel, take the bearing only from the target MAC's frames
            # (802.11b beacons + OFDM on 2.4 GHz, OFDM on 5 GHz), save its bursts' IQ on lock for the recording.
            # "continuous" = --stream: the radio never stops, a 2 s rolling buffer is decoded behind it by
            # worker processes (falls back to record-decode-repeat by itself if the stream cannot start).
            w = self.wifi_target
            return [sys.executable, "df_blade.py", "--channel", str(w["channel"]), "--band", w["band"],
                    "--mac", w["mac"], "--spacing", str(self.spacing), "--secs", "0.1",
                    "--average", str((opts or {}).get("average") or 5), "--timing", "--save-iq", "lock"] + (
                    ["--stream", "--buffer", "2", "--workers", str(w.get("workers") or 4)] if w.get("stream", True)
                    else []) + (
                    ["--ofdm-only"] if w.get("ofdm_only") else []) + ["--cal-file", self.cal_path()], None
        if name == "df" and self.df_mode == "freq" and self.freq_target:
            # 2G / 5G cell: frequency-mode DF on its channel (the SDR has no BSIC / NR-PCI gate yet, so the
            # strongest signal on that channel wins; 2G is narrowed to its own 200 kHz channel).
            f = self.freq_target
            if f["tech"] == "UMTS":
                # one-NodeB DF: only this PSC's own CPICH feeds the bearing (no PSC = strongest on the UARFCN)
                return [sys.executable, "df_blade.py", "--uarfcn", str(f["chan"])] + (
                    ["--psc", str(f["id"]), "--secs", "0.1", "--average", str((opts or {}).get("average") or 5),
                     "--timing"] if f.get("id") is not None else ["--secs", "0.2"]) + [
                    "--spacing", str(self.spacing), "--cal-file", self.cal_path()], None
            if f["tech"] == "NR" and f.get("id") is not None:
                # one-gNB DF: only this PCI's own SS/PBCH blocks feed the bearing, every block logged per beam
                # continuous: the radio never stops; the gNB is found once, then every burst set is followed
                return [sys.executable, "df_blade.py", "--nr-arfcn", str(f["chan"]), "--pci", str(f["id"]),
                        "--stream", "--buffer", "2",
                        "--spacing", str(self.spacing), "--secs", "0.2", "--average",
                        str((opts or {}).get("average") or 5), "--timing", "--cal-file", self.cal_path()], None
            if f["tech"] == "GSM" and f.get("id") is not None:
                # one-BTS DF: only this BSIC's own SCH + FCCH bursts feed the bearing
                # continuous: the radio never stops; the cell is found once then followed burst by burst
                # (falls back to record-decode-repeat by itself if the stream cannot start)
                return [sys.executable, "df_blade.py", "--arfcn", str(f["chan"]), "--bsic", str(f["id"]),
                        "--stream", "--buffer", "2",
                        "--spacing", str(self.spacing), "--secs", "0.25", "--average",
                        str((opts or {}).get("average") or 5), "--timing", "--cal-file", self.cal_path()], None
            return [sys.executable, "df_blade.py", "--arfcn" if f["tech"] == "GSM" else "--nr-arfcn", str(f["chan"]),
                    "--spacing", str(self.spacing), "--secs", "0.2", "--cal-file", self.cal_path()], None
        if name == "df":
            # save the target's raw IQ on lock (rate-limited, pruned) so a recording always carries the
            # ground-truth samples for the cell being direction-found - the evidence for a congested-channel hit.
            return [sys.executable, "df_blade.py", "--watch-target", self.df_target_path(),
                    "--spacing", str(self.spacing), "--secs", "0.5", "--average", str((opts or {}).get("average")
                    or 5), "--timing", "--save-iq", "lock"] + (
                    ["--bw-rb", str(opts["bw"])] if (opts or {}).get("bw") else []) + [
                    "--cal-file", self.cal_path()], None
        cmd, err = W.spec_extra(self, name)
        if cmd is not None or err is not None:
            return cmd, err
        cmd, err = build_cmd(self, name, targets, opts)
        return cmd, err

    def start(self, name, targets="", opts=None):
        if name == "df":
            self.df_opts = opts
        cmd, err = self.spec(name, targets, opts)
        if err:
            return err
        if cmd is None:
            return "unknown tool %s" % name
        if name == "df":
            cmd = cmd + W.df_gain_args(self, cmd)
        with self.lock:
            if self.running(name):
                return "%s already running" % name
            busy = W.blade_conflict(self, name)
            if busy:
                return "the blade is in use by %s - stop it first (or give each blade a role in Settings)" % busy
            logpath = os.path.join(self.logdir, "%s.log" % name)
            logf = open(logpath, "ab", buffering=0)
            logf.write(("\n=== %s  start: %s ===\n" % (C.utc_iso(), " ".join(cmd))).encode())
            # HOME = the real user's home (the same one field_dir() resolves to), so a tool's default ~/field
            # output lands where the dashboard reads it. Under `sudo python3 webdash.py` sudo sets HOME=/root, so
            # a tool expanding ~/field wrote to /root/field while the dashboard read /home/<user>/field and the
            # result tables stayed empty. Pin them to the same place.
            env = dict(os.environ, LD_LIBRARY_PATH=os.environ.get("LD_LIBRARY_PATH", "/usr/local/lib"),
                       HOME=C.user_home(), STATUS_LINES="1", PYTHONUNBUFFERED="1")  # flush lines for a live terminal
            env.pop("FBS_BLADE", None)
            if W.uses_blade(name) and W.blade_for(name):
                env["FBS_BLADE"] = W.blade_for(name)                  # the blade picked for this role (Settings)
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
                # SIGINT = Ctrl-C: the tools catch it and print their summary table before exiting, exactly as
                # they do from the command line. (SIGTERM would kill them before the summary.)
                os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            except (OSError, ProcessLookupError):
                pass
        for _ in range(80):                                          # give it up to ~8 s to print its summary
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:                                      # still going: escalate TERM then KILL
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(os.getpgid(proc.pid), sig)
                except (OSError, ProcessLookupError):
                    pass
                for _ in range(20):
                    if proc.poll() is not None:
                        break
                    time.sleep(0.1)
                if proc.poll() is not None:
                    break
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
        for name in [t["k"] for t in TOOLS] + ["df"] + W.extra_jobs():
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

    def cal_path(self):
        return os.path.join(self.field, "df_cal.json")

    def cal_key(self):
        """(calibration key, per-burst key) of what DF is pointed at now: the cable/receiver phase offset depends
        on frequency, so each Wi-Fi channel / LTE EARFCN keeps its own zero."""
        if self.df_mode == "wifi" and self.wifi_target:
            w = self.wifi_target
            return "wifi:%s:%s" % (w["band"], w["channel"]), w["mac"]
        if self.df_mode == "freq" and self.freq_target:
            f = self.freq_target
            if f.get("id") is not None:
                t = _CAL_TECH[f["tech"]]
                return "%s:%s" % (t, f["chan"]), "%s:%s:%s" % (t, f["chan"], f["id"])
            return "%s:%s" % (_CAL_TECH[f["tech"]], f["chan"]), freq_label(f)
        try:
            import df_target
            fp, _ = df_target.read_target(self.df_target_path())
        except Exception:
            fp = None
        if fp and fp.get("earfcn") is not None and fp.get("pci") is not None:
            return "lte:%s" % fp["earfcn"], "lte:%s:%s" % (fp["earfcn"], fp["pci"])
        return None, None

    def cal_table(self):
        try:
            with open(self.cal_path()) as f:
                return json.load(f) or {}
        except (OSError, ValueError):
            return {}

    def df_zero(self, action):
        """'zero': the array is pointing straight at the target now (it is at 0 deg), so whatever phase the last
        ~10 s of its bursts show is the setup's own offset - save it for this frequency and restart DF with it.
        'clear': forget this frequency's offset."""
        key, bkey = self.cal_key()
        if not key:
            return "point DF at a cell or Wi-Fi device first"
        tab = self.cal_table()
        if action == "clear":
            tab.pop(key, None)
            msg = "zero offset cleared for %s" % key
        else:
            if self.df_mode == "freq" and bkey.count(":") < 2:
                rows = _freq_rows(os.path.join(self.field, "df.csv"), bkey, self.t0)
            else:
                rows = _wifi_bursts(os.path.join(self.field, "df_bursts.csv"), bkey, self.t0, n=2000)
            # only bursts measured with the CURRENT offset: anything from before the last zero (DF restarts then)
            # still carries the old residual, so a second press would apply the same correction twice
            last = DB._epoch((tab.get(key) or {}).get("utc") or "") or 0
            rows = [r for r in rows if (DB._epoch(r["t_full"]) or 0) > last + 2]
            if rows:
                newest = DB._epoch(rows[0]["t_full"]) or 0
                rows = [r for r in rows if (DB._epoch(r["t_full"]) or 0) >= newest - 10]
            strong = [r for r in rows if "strong" in r["frame"]]
            use = [r for r in (strong or rows) if r.get("dphi") not in ("", None)]
            if len(use) < 10:
                return "need at least 10 readings from the target in the last 10 s to zero (have %d) - let DF run" % len(use)
            ph = [float(r["dphi"]) for r in use]
            mean = math.atan2(sum(math.sin(p) for p in ph), sum(math.cos(p) for p in ph))
            old = float((tab.get(key) or {}).get("cal_phase") or 0.0)
            new = (old + mean + math.pi) % (2 * math.pi) - math.pi
            tab[key] = {"cal_phase": round(new, 4), "utc": C.utc_iso(), "bursts": len(use),
                        "spacing": self.spacing, "was_deg": _med([float(r["bearing"]) for r in use if r["bearing"]])}
            msg = "zeroed %s: offset %+.3f rad from %d bursts (it read %s deg)" % (
                key, new, len(use), tab[key]["was_deg"])
        tmp = self.cal_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(tab, f, indent=1)
        os.replace(tmp, self.cal_path())
        if self.running("df"):
            self.stop("df")
            self.start("df", opts=self.df_opts)
        return msg

    def set_wifi_target(self, b):
        """Point DF at one Wi-Fi device (MAC-gated): validate, switch DF to Wi-Fi mode and (re)start it."""
        mac = str(b.get("mac") or "").strip().lower().replace("-", ":")
        if not re.match(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$", mac):
            return "need a MAC like aa:bb:cc:dd:ee:ff (got %r)" % (b.get("mac") or "")
        band = str(b.get("band") or "").strip()
        band = "2.4" if band.startswith("2") else ("6" if band.startswith("6") else ("5" if band else ""))
        try:
            ch = int(str(b.get("channel") or "").strip())
        except ValueError:
            return "need a Wi-Fi channel number (e.g. 6 or 36)"
        if not band:
            band = "2.4" if ch <= 14 else "5"
        self.wifi_target = {"mac": mac, "channel": ch, "band": band, "ssid": str(b.get("ssid") or "")[:64],
                            "stream": b.get("stream", True) is not False,
                            "workers": max(1, min(8, int(b.get("workers") or 4)))}
        # the scan's standards column ("g/n/ax", "b/g/n" ...): no 802.11b -> 2.4 GHz DF can skip the 802.11b work
        std = str(b.get("std") or "") or _scanned_std(self.field, mac)    # typed MAC: look it up in the scan
        self.wifi_target["std"] = std[:40]
        self.wifi_target["ofdm_only"] = bool(band == "2.4" and std and not re.search(r"(^|[/\s])b([/\s]|$)", std))
        self.df_mode = "wifi"
        if self.running("df"):
            self.stop("df")
        return self.start("df", opts={"average": b.get("average")})

    def set_freq_target(self, b):
        """Point DF at a 2G cell (ARFCN, BSIC), a 3G cell (UARFCN, PSC) or a 5G cell (NR-ARFCN, PCI)."""
        tech = str(b.get("tech") or "").upper()
        try:
            chan = int(b.get("chan"))
        except (TypeError, ValueError):
            return "need a channel number"
        if tech not in ("GSM", "NR", "UMTS"):
            return "unknown technology %r" % tech
        self.freq_target = {"tech": tech, "chan": chan, "id": b.get("id"), "operator": b.get("operator") or "",
                            "cell_id": b.get("cell_id")}
        self.df_mode = "freq"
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
        """Stop every tool at once (Ctrl-C to all, then TERM / KILL whatever is left after ~8 s)."""
        with self.lock:
            procs = [i["proc"] for i in self.procs.values()]
        for sig, wait in ((signal.SIGINT, 80), (signal.SIGTERM, 20), (signal.SIGKILL, 20)):
            left = [p for p in procs if p.poll() is None]
            if not left:
                break
            for p in left:
                try:
                    os.killpg(os.getpgid(p.pid), sig)
                except (OSError, ProcessLookupError):
                    pass
            for _ in range(wait):
                if all(p.poll() is not None for p in left):
                    break
                time.sleep(0.1)
        for name in list(self.procs):
            self.stop(name)


def kill_leftovers():
    """Tools a previous dashboard started and never stopped (it was killed without Ctrl-C): they keep the modems
    and the blade busy and write into the same logs. A dashboard tool is a session leader (start_new_session)
    running a script from this folder whose parent is gone (adopted by init) - a tool you started yourself in a
    terminal is not, so it is left alone. Returns what was stopped."""
    me, found = os.getpid(), []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        pid = int(pid)
        try:
            stat = open("/proc/%d/stat" % pid).read()
            fields = stat[stat.rindex(")") + 2:].split()
            ppid, sid = int(fields[1]), int(fields[3])
            cwd = os.path.realpath("/proc/%d/cwd" % pid)
            cmd = open("/proc/%d/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(errors="replace")
        except (OSError, ValueError, IndexError):
            continue
        if sid != pid or cwd != os.path.realpath(HERE) or ".py" not in cmd or "webdash.py" in cmd:
            continue
        try:
            pcomm = open("/proc/%d/comm" % ppid).read().strip() if ppid > 1 else "init"
        except OSError:
            pcomm = "?"
        if ppid != 1 and pcomm not in ("systemd", "init", "?"):
            continue
        found.append((pid, cmd.strip()[:90]))
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        alive = []
        for pid, _ in found:
            try:
                os.killpg(pid, sig)
                alive.append(pid)
            except (OSError, ProcessLookupError):
                pass
        if not alive:
            break
        for _ in range(40):
            if not any(os.path.exists("/proc/%d" % p) and "zombie" not in _state(p) for p in alive):
                break
            time.sleep(0.1)
    return found


def _state(pid):
    try:
        return open("/proc/%d/status" % pid).read().split("State:")[1].split("\n")[0].lower()
    except (OSError, IndexError):
        return "zombie"

    def clear_log(self, name=None):
        """Truncate one tool's output log (or all of them) so the live-output pane starts fresh. A running tool
        keeps writing to the same file, so new lines appear again straight away."""
        names = [name] if name else ([t["k"] for t in TOOLS] + ["df"] + W.extra_jobs())
        for n in names:
            p = os.path.join(self.logdir, "%s.log" % n)
            try:
                open(p, "wb").close()
            except OSError:
                pass
        return "cleared %s" % (name or "all output")


# --------------------------------------------------------------------------------------------- state assembly
_CAL_TECH = {"GSM": "gsm", "NR": "nr", "UMTS": "umts"}


def freq_label(f):
    """The label df_blade writes into df.csv for a frequency-mode 2G/3G/5G target."""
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


REC = {"on": False, "dir": None, "label": "", "started": 0.0, "pcaps": set(), "iq": set(), "rows": 0, "logstart": {}}
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")              # strip terminal colour codes for the web view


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
        elif glob.glob(os.path.join(d, "*", "ttyUSB*")) or glob.glob(os.path.join(d, "*", "tty", "ttyACM*")):
            other += 1
    _HW.update(t=time.time(), v={"blade": blade, "quectel": quectel, "modems": other})
    return _HW["v"]


def target_mhz(t):
    """Downlink centre frequency (MHz) of a DF target - 2G ARFCN, 5G NR-ARFCN or 4G EARFCN - or None."""
    try:
        if t.get("freq"):
            import df_blade as D
            if t.get("tech") == "UMTS":
                import umts_phy as U
                return U.uarfcn_mhz(int(t["chan"]))
            return D.gsm_arfcn_to_mhz(int(t["chan"])) if t.get("tech") == "GSM" else D.nr_arfcn_to_mhz(int(t["chan"]))
        if t.get("earfcn") is not None:
            import lte_decode as L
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
    """The newest 'stream:' line of the continuous Wi-Fi DF (df_blade --stream), as named figures."""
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


_RE_DFT = re.compile(r"capture ([\d.]+) ms \+ acquire ([\d.]+) ms \+ bearing ([\d.]+) ms = "
                     r"([\d.]+) ms/reading \(chunk ([\d.]+) ms at ([\d.]+) Msps\)")
_RE_STAB = re.compile(r"stability \((\w+)\): up ([\d.]+) s\s+(\d+) readings \(([\d.]+)/s\)\s+acquired (\d+)x"
                      r"\s+not-seen (\d+)x\s+clone-flags (\d+)x\s+median confidence ([\d.n-]+)"
                      r"\s+median jitter \+-([\d.nan-]+) deg")
_RE_LTET = re.compile(r"timing: PCI (\S+) decode ([\d.]+) ms -> (.+)")
_RE_DEC = re.compile(r"timing:\s+(.*?)\s+decode\s+([\d.]+)\s*ms\s*->\s*(.+)")   # any module's per-cell decode line
_RE_NRMIB = re.compile(r"MIB-check ([\d.]+) ms for (\d+) cell")                 # 5G search+MIB time per recording
_MODLABEL = {"lte": "LTE 4G", "nr": "5G NR", "gsm": "GSM 2G", "wifi": "Wi-Fi"}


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
    for line in (DB.tail(os.path.join(sup.logdir, "df.log"), 400) if sup.running("df") else []):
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
    for line in (reversed(DB.tail(os.path.join(sup.logdir, "df.log"), 400)) if sup.running("df") else []):
        m = _RE_STAB.search(line)
        if m:
            g = m.groups()
            out["stability"] = {"kind": g[0], "up_s": round(float(g[1])), "readings": int(g[2]),
                                "rate": float(g[3]), "acquired": int(g[4]), "notseen": int(g[5]),
                                "clone": int(g[6]), "conf": g[7], "jitter": g[8]}
            break
    # ---- decode time per module (LTE 4G / 5G NR / GSM 2G / Wi-Fi), from each tool's --timing lines ----------
    dec = {}
    for mod, label in _MODLABEL.items():
        if not sup.running(mod):                               # only show a module's decode time while it runs
            continue
        rows, mib = [], None
        for line in DB.tail(os.path.join(sup.logdir, "%s.log" % mod), 400):
            m = _RE_DEC.search(line)
            if m:
                try:
                    rows.append((m.group(1).strip(), float(m.group(2)), m.group(3).strip()))
                except ValueError:
                    pass
            mm = _RE_NRMIB.search(line)
            if mm:
                mib = round(float(mm.group(1)))
        if rows:
            recent = [r[1] for r in rows[-window:]]
            d = {"label": label, "id": rows[-1][0], "last": round(rows[-1][1]), "med": _med(recent),
                 "result": rows[-1][2], "n": len(rows)}
            if mib is not None:                                # 5G: the search+MIB time per recording
                d["mib"] = mib
            dec[mod] = d
    if dec:
        out["decode"] = dec
    return out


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


# ---- per-frequency "attempts" tables: one row for every freq/channel a scan steps through, even empty ones,
# ---- with what it found, parsed straight from each tool's live log. Categories are unified across the tools so
# ---- one filter works for all: ok = fully decoded, part = partial (e.g. MIB only / signal but no ID), none =
# ---- a signal but nothing usable, empty = nothing there. Each row keeps its own precise label for the pill. -----
_CAT_RANK = {"ok": 3, "part": 2, "none": 1, "empty": 0}
_RE_PASS = re.compile(r"\bPass (\d+)\b")


def _running_or_recent(sup, tool):
    path = os.path.join(sup.logdir, "%s.log" % tool)
    try:
        return sup.running(tool) or os.path.getmtime(path) > time.time() - 900, path
    except OSError:
        return sup.running(tool), path


def _finish(atts, cols, label):
    rows = [{"cat": a.get("cat", "empty"), "vals": [a.get(src, "") for _lbl, src in cols]} for a in atts[-80:][::-1]]
    return {"label": label, "cols": [c[0] for c in cols], "rows": rows}


# Each run the dashboard launches is marked in the tool's log with a "=== <utc>  start: ... ===" line
# (see Supervisor.start). The attempts tables must show only the newest run, or they mix in carriers and
# decodes from previous runs and stop matching the live terminal. _this_run() cuts the tail at the last marker.
_RE_RUNSTART = re.compile(r"===\s.*\bstart:\s")


def _this_run(lines):
    lines = list(lines)
    cut = 0
    for i, ln in enumerate(lines):
        if _RE_RUNSTART.search(ln):
            cut = i + 1
    return lines[cut:]


# ---- LTE 4G: one row per EARFCN carrier ----
_RE_CAR = re.compile(r"==\s*([\d.]+)\s*MHz\s+EARFCN\s+(\d+)\s+band\s+(\S+)")
_RE_AUTOGAIN = re.compile(r"auto gain:\s*(?:RX1 )?(\d+)\s*->\s*(\d+)\s*dB")
_RE_RXGAIN = re.compile(r"RX1 level.*\bgain (\d+)")
_RE_RXLEVEL = re.compile(r"RX[12] level\s+([-\d.]+)\s*dBFS")   # received carrier power (rises as you near a tower)
_RE_FOUND = re.compile(r"PCI (\d+)\s*\(strength ([\d.]+)")
_RE_TIMING = re.compile(r"timing:\s*PCI (\d+)\s+decode\s+([\d.]+)\s*ms\s*->\s*(.+?)\s*$")
_RE_DECODED = re.compile(r"PCI (\d+)\s+(?:decoded|still on air)\s+Cell ID (\d+)"
                         r"(?: \(eNB (\d+), sector (\d+)\))?(?:\s+TAC (\d+))?\s+(.+?)\s+(\d{3})-(\d{2,3})\b")
_RE_CARDONE = re.compile(r"carrier done in ([\d.]+)\s*s")
_RE_STARTED = re.compile(r"started (\d{2}:\d{2}:\d{2})")


def _cat_of(text):
    t = (text or "").lower()
    if "sib1" in t:
        return "ok", "MIB+SIB1"
    if "mib" in t:
        return "part", "MIB only"
    return "none", "nothing"


def _lte_attempts(sup):
    ok, path = _running_or_recent(sup, "lte")
    if not ok:
        return None
    cur_pass, atts, cur = [0], [], [None]

    def close():
        # One row per genuinely decoded cell. A carrier can decode several cells: different PCIs, or even a
        # second cell on the SAME PCI (interference cancellation), so cells are keyed by (PCI, Cell ID) and a
        # MIB-only partial by (PCI, "mib"). A PCI the cell search HEARD but could not decode gets a "nothing"
        # row; PCIs the decoder only tried on a hunch (same sync-group) and heard nothing are not shown.
        c = cur[0]
        if not c:
            return
        gain = c["gain"]
        if c["gain_from"] and gain and c["gain_from"] != gain:
            gain = "%s (%s→%s)" % (gain, c["gain_from"], gain)
        level = c["level"]
        base = {"loop": c["loop"], "started": c["started"], "mhz": c["mhz"], "earfcn": c["earfcn"],
                "band": c["band"], "gain": gain, "took": c["took"], "level": level}

        def mkrow(**kw):
            r = dict(base, pci="", result="", cat="empty", cell_id="", operator="",
                     enb="", sector="", tac="", rx="", decode_ms="", strength="")
            r.update(kw)
            atts.append(r)

        cells = list(c["cells"].values())
        decoded_pcis = {d["pci"] for d in cells}
        undecoded = [p for p in c["heard"] if p not in decoded_pcis]   # heard but no MIB/SIB1
        if cells or undecoded:
            for d in cells:
                mkrow(pci=d["pci"], result=d["label"], cat=d["cat"], cell_id=d.get("cell_id", ""),
                      operator=d.get("operator", ""), enb=d.get("enb", ""), sector=d.get("sector", ""),
                      tac=d.get("tac", ""), rx=d.get("rx", ""), decode_ms=d.get("ms", ""),
                      strength=c["strength"].get(d["pci"], ""))
            for p in undecoded:
                mkrow(pci=p, result="nothing", cat="none", decode_ms=c["attempt_ms"].get(p, ""),
                      strength=c["strength"].get(p, ""))
        else:
            mkrow(pci="-", result="no cell", cat="empty")
        cur[0] = None

    for line in _this_run(DB.tail(path, 1200)):
        line = _ANSI.sub("", line)
        mp = _RE_PASS.search(line)
        if mp:
            cur_pass[0] = int(mp.group(1))
        mc = _RE_CAR.search(line)
        if mc:
            close()
            mst = _RE_STARTED.search(line)
            cur[0] = {"loop": cur_pass[0] or 1, "started": mst.group(1) if mst else "", "mhz": mc.group(1),
                      "earfcn": mc.group(2), "band": mc.group(3), "gain": "", "gain_from": "", "took": "",
                      "heard": [], "cells": {}, "last_ms": {}, "attempt_ms": {}, "full": set(),
                      "level": "", "strength": {}}
            continue
        c = cur[0]
        if not c:
            continue
        mcd = _RE_CARDONE.search(line)
        if mcd:
            c["took"] = round(float(mcd.group(1)), 1)        # wall-clock seconds this carrier took, end to end
        g = _RE_AUTOGAIN.search(line)
        if g:
            c["gain_from"], c["gain"] = g.group(1), g.group(2)
        elif _RE_RXGAIN.search(line):
            c["gain"] = _RE_RXGAIN.search(line).group(1)
        ml = _RE_RXLEVEL.search(line)                        # strongest antenna level this carrier (received power)
        if ml:
            lv = float(ml.group(1))
            if c["level"] == "" or lv > float(c["level"]):
                c["level"] = "%.0f" % lv
        for pci, strength in _RE_FOUND.findall(line):      # PCIs the cell search actually heard, with sync strength
            if int(pci) not in c["heard"]:
                c["heard"].append(int(pci))
            c["strength"][int(pci)] = ("%.0f" % float(strength)) if strength else ""
        mt = _RE_TIMING.search(line)
        if mt:
            pci, ms = int(mt.group(1)), round(float(mt.group(2)))
            cat, label = _cat_of(mt.group(3))
            c["last_ms"][pci] = ms
            c["attempt_ms"][pci] = ms
            if cat == "part" and pci not in c["full"]:      # MIB only, no Cell ID (kept unless a full decode lands)
                c["cells"]["m%d" % pci] = {"pci": pci, "cat": "part", "label": "MIB only", "ms": ms}
        md = _RE_DECODED.search(line)
        if md:
            pci, cell_id = int(md.group(1)), md.group(2)
            mr = _RE_RX.search(line)
            c["full"].add(pci)
            c["cells"].pop("m%d" % pci, None)               # a full decode supersedes a MIB-only row for this PCI
            c["cells"]["f%d_%s" % (pci, cell_id)] = {
                "pci": pci, "cat": "ok", "label": "MIB+SIB1", "cell_id": cell_id,
                "enb": md.group(3) or "", "sector": md.group(4) or "", "tac": md.group(5) or "",
                "operator": "%s %s-%s" % (md.group(6).strip(), md.group(7), md.group(8)),
                "ms": c["last_ms"].get(pci, ""), "rx": ("%s/%s" % (mr.group(1), mr.group(2))) if mr else ""}
    close()
    cols = [("Loop", "loop"), ("Started", "started"), ("MHz", "mhz"), ("EARFCN", "earfcn"), ("Band", "band"),
            ("Gain", "gain"), ("PCI", "pci"), ("Strength", "strength"), ("Level dBFS", "level"),
            ("Result", "result"), ("Cell ID", "cell_id"),
            ("Operator", "operator"), ("eNB", "enb"), ("Sector", "sector"), ("TAC", "tac"), ("RX1/RX2", "rx"),
            ("decode ms", "decode_ms"), ("Took s", "took")]
    return _finish(atts, cols, TOOLBYK["lte"]["label"])


# ---- 5G NR: one row per recording (SSB) frequency ----
_RE_NR_BAND = re.compile(r"5G\s+(n\d+)\b")      # the band heading "5G n78 ..."; not "no 5G cell"
_RE_NR_MIBCK = re.compile(r"timing:\s*([\d.]+) MHz\s+MIB-check ([\d.]+) ms for (\d+) cell")
_RE_NR_SIB = re.compile(r"timing:\s*PCI (\d+)\s+SIB1 decode ([\d.]+) ms\s*->\s*(.+?)\s*$")
_RE_NR_CELL = re.compile(r"PCI (\d+)\s+([\d.]+) MHz.*?decoded\s+NCI (\d+)\s+TAC (\S+)\s+(\S+)\s+(\d+)-(\d+)")
_RE_NR_NO = re.compile(r"([\d.]+) MHz:\s*(no 5G cell|(\d+) sync peaks?, no MIB)")


def _nr_attempts(sup):
    ok, path = _running_or_recent(sup, "nr")
    if not ok:
        return None
    cur_pass, band, atts, cur = [0], [""], [], [None]

    def close():
        # One row per decoded 5G cell. A single SSB frequency can carry several cells (different PCIs), each
        # keyed by (PCI, NCI); a PCI that got MIB but no SIB1 is a partial row; otherwise one summary row.
        c = cur[0]
        if not c:
            return
        base = {"loop": c["loop"], "started": c["started"], "fc": c["fc"], "band": c["band"],
                "mib_ms": c["mib_ms"]}

        def mkrow(**kw):
            r = dict(base, pci="", result="", cat="empty", nci="", tac="", operator="", rx="", sib_ms="")
            r.update(kw)
            atts.append(r)

        cells = list(c["cells"].values())
        if cells:
            for d in cells:
                mkrow(pci=d["pci"], result=d["label"], cat=d["cat"], nci=d.get("nci", ""), tac=d.get("tac", ""),
                      operator=d.get("operator", ""), rx=d.get("rx", ""), sib_ms=d.get("sib_ms", ""))
        else:
            mkrow(result=c["result"], cat=c["cat"])
        cur[0] = None

    def at_for(fc):
        if cur[0] and cur[0]["fc"] == fc:
            return cur[0]
        close()
        cur[0] = {"loop": cur_pass[0] or 1, "started": "", "fc": fc, "band": band[0], "mib_ms": "",
                  "cat": "empty", "result": "no 5G cell", "cells": {}, "sib_ms": {}, "full": set()}
        return cur[0]

    for line in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", line)
        mp = _RE_PASS.search(line)
        if mp:
            cur_pass[0] = int(mp.group(1))
        mb = _RE_NR_BAND.search(line)
        if mb:
            band[0] = mb.group(1)
        mm = _RE_NR_MIBCK.search(line)
        if mm:
            a = at_for(mm.group(1))
            a["mib_ms"] = round(float(mm.group(2)))
            a["cat"], a["result"] = "part", "MIB (%s cell)" % mm.group(3)
            st = _RE_STARTED.search(line)
            if st:
                a["started"] = st.group(1)
            continue
        mc = _RE_NR_CELL.search(line)                       # a fully decoded cell (printed before its SIB1 timing)
        if mc:
            a = at_for("%.1f" % float(mc.group(2)))
            pci, nci = int(mc.group(1)), mc.group(3)
            mr = _RE_RX.search(line)
            a["full"].add(pci)
            a["cells"].pop("m%d" % pci, None)
            a["cells"]["f%d_%s" % (pci, nci)] = {
                "pci": pci, "cat": "ok", "label": "MIB+SIB1", "nci": nci, "tac": mc.group(4),
                "operator": "%s %s-%s" % (mc.group(5), mc.group(6), mc.group(7)),
                "rx": ("%s/%s" % (mr.group(1), mr.group(2))) if mr else "", "sib_ms": a["sib_ms"].get(pci, "")}
            continue
        ms = _RE_NR_SIB.search(line)
        if ms and cur[0]:
            a = cur[0]
            pci, sib_ms, got = int(ms.group(1)), round(float(ms.group(2))), ms.group(3)
            a["sib_ms"][pci] = sib_ms
            key = next((k for k in a["cells"] if k.startswith("f%d_" % pci)), None)
            if key:
                a["cells"][key]["sib_ms"] = sib_ms         # attach timing to the cell decoded just above
            elif pci not in a["full"]:                      # MIB decoded but SIB1 did not: a partial cell
                a["cells"]["m%d" % pci] = {"pci": pci, "cat": "part", "label": "MIB (no SIB1)", "sib_ms": sib_ms}
            continue
        mn = _RE_NR_NO.search(line)
        if mn:
            a = at_for(mn.group(1))
            st = _RE_STARTED.search(line)
            if st:
                a["started"] = st.group(1)
            if not a["cells"]:
                if mn.group(3):
                    a["cat"], a["result"] = "none", "%s peaks, no MIB" % mn.group(3)
                else:
                    a["cat"], a["result"] = "empty", "no 5G cell"
    close()
    cols = [("Loop", "loop"), ("Started", "started"), ("SSB MHz", "fc"), ("Band", "band"), ("PCI", "pci"),
            ("Result", "result"), ("NCI", "nci"), ("TAC", "tac"), ("Operator", "operator"), ("RX1/RX2", "rx"),
            ("MIB-check ms", "mib_ms"), ("SIB1 ms", "sib_ms")]
    return _finish(atts, cols, TOOLBYK["nr"]["label"])


# ---- GSM 2G: one row per ARFCN ----
_RE_GSM_CHK = re.compile(r"pass (\d+): checking ARFCN (\d+) \(([\d.]+) MHz\)")
_RE_GSM_DEC = re.compile(r"timing:\s*ARFCN (\d+)\s+decode\s+([\d.]+)\s*ms\s*->\s*Cell ID (\d+)")
_RE_GSM_CELL = re.compile(r"ARFCN\s+(\d+)\s+[\d.]+ MHz\s+Cell ID\s+(\d+)\s+LAC\s+(\d+)\s+(\S+)\s+(\d{3})-(\d{2,3})")
_RE_GSM_SIG = re.compile(r"ARFCN\s+(\d+)\s+[\d.]+ MHz\s+(GSM signal, no cell|no GSM signal)")


def _gsm_attempts(sup):
    ok, path = _running_or_recent(sup, "gsm")
    if not ok:
        return None
    atts, by = [], {}

    def row(arfcn, pass_n=None, mhz=None):
        a = by.get(arfcn)
        if a is None:
            a = by[arfcn] = {"loop": pass_n or 1, "started": "", "arfcn": arfcn, "mhz": mhz or "", "cat": "empty",
                             "result": "not checked", "cell_id": "", "operator": "", "lac": "", "decode_ms": ""}
            atts.append(a)
        return a

    for line in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", line)
        mk = _RE_GSM_CHK.search(line)
        if mk:
            a = row(mk.group(2), int(mk.group(1)), mk.group(3))
            a["loop"] = int(mk.group(1))
            st = _RE_STARTED.search(line)
            if st:
                a["started"] = st.group(1)
            continue
        md = _RE_GSM_DEC.search(line)
        if md:
            a = row(md.group(1))
            a["cat"], a["result"] = "ok", "Cell ID"
            a["decode_ms"], a["cell_id"] = round(float(md.group(2))), md.group(3)
            continue
        mc = _RE_GSM_CELL.search(line)
        if mc:
            a = row(mc.group(1))
            a["cell_id"], a["lac"], a["operator"] = mc.group(2), mc.group(3), mc.group(4)
            a["cat"] = "ok"
            continue
        msig = _RE_GSM_SIG.search(line)
        if msig:
            a = row(msig.group(1))
            if a["cat"] == "ok":            # a later pass with no signal must not wipe an earlier decode
                continue
            if "no GSM signal" in msig.group(2):
                a["cat"], a["result"] = "empty", "no signal"
            else:
                a["cat"], a["result"] = "part", "signal, no cell"
    cols = [("Loop", "loop"), ("Started", "started"), ("ARFCN", "arfcn"), ("MHz", "mhz"), ("Result", "result"),
            ("Cell ID", "cell_id"), ("Operator", "operator"), ("LAC", "lac"), ("decode ms", "decode_ms")]
    return _finish(atts, cols, TOOLBYK["gsm"]["label"])


# ---- Wi-Fi: one row per channel per sweep ----
_RE_WIFI_CH = re.compile(r"sweep (\d+):\s*([\d.]+) GHz channel (\d+) \((\d+) MHz\)")
_RE_WIFI_T = re.compile(r"timing:\s*ch (\S+)\s+decode\s+([\d.]+)\s*ms\s*->\s*(\d+) beacon\(s\), (\d+) AP\(s\)")


def _wifi_attempts(sup):
    ok, path = _running_or_recent(sup, "wifi")
    if not ok:
        return None
    atts, cur = [], [None]
    for line in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", line)
        mk = _RE_WIFI_CH.search(line)
        if mk:
            st = _RE_STARTED.search(line)
            cur[0] = {"loop": mk.group(1), "started": st.group(1) if st else "", "band": mk.group(2),
                      "channel": mk.group(3), "mhz": mk.group(4),
                      "beacons": "", "aps": "", "cat": "empty", "result": "nothing", "decode_ms": ""}
            atts.append(cur[0])
            continue
        mt = _RE_WIFI_T.search(line)
        if mt and cur[0]:
            a = cur[0]
            a["decode_ms"], a["beacons"], a["aps"] = round(float(mt.group(2))), mt.group(3), mt.group(4)
            if int(mt.group(4)) > 0:
                a["cat"], a["result"] = "ok", "%s AP(s)" % mt.group(4)
            elif int(mt.group(3)) > 0:
                a["cat"], a["result"] = "none", "signal, no AP"
            else:
                a["cat"], a["result"] = "empty", "nothing"
    cols = [("Sweep", "loop"), ("Started", "started"), ("Band", "band"), ("Ch", "channel"), ("MHz", "mhz"),
            ("Beacons", "beacons"), ("APs", "aps"), ("Result", "result"), ("decode ms", "decode_ms")]
    return _finish(atts, cols, TOOLBYK["wifi"]["label"])


# ---- LTE track carrier (camp on one EARFCN): one row per cell (PCI) on that carrier ----
_RE_TRK_HEAD = re.compile(r"LTE tracking\s+EARFCN (\d+)\s+([\d.]+) MHz\s+band (\S+)")
_RE_TRK_NEW = re.compile(r"NEW PCI (\d+) \(strength ([\d.]+), ([^)]+)\)")
_RE_TRK_LINE = re.compile(r"^\s*PCI (\d+)\s+(.+?)\s+\[([^\]]+)\]\s*(?:decode [\d.]+s)?\s*$")
_RE_DEC_SECS = re.compile(r"\]\s+decode ([\d.]+)s\s*$")   # a not-decoded result_line: status + how
_RE_TRK_CYCLE = re.compile(r"#(\d+)\s+([\d.]+)s\s+gain")


_RE_TRK_HEADM = re.compile(r"LTE tracking\s+\d+ carriers: EARFCN ([\d ]+)")
_RE_TRK_CYC = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+(?:E(\d+)\s+)?#(\d+)\s+([\d.]+)s\s+gain\s+(\S+)\s+(.*?dBFS(?: CLIPPING)?)\s+(.*?)\s*"
                         r"(?:\(record ([\d.]+)s, (quick check|search) ([\d.]+)s(?:, decode ([\d.]+)s)?(, full)?(?:, air covered (\d+)%)?\))?\s*$")


def _lte_mhz(earfcn):
    try:
        import lte_decode as L
        m = L.earfcn_to_mhz(int(earfcn))
        return ("%.1f" % m, str(L.mhz_to_earfcn(m)[1])) if m else ("", "")
    except Exception:                                       # noqa: BLE001
        return ("", "")


def _lte_track_parse(sup):
    """Walk this run of LTE track carrier's output once -> (per-cell rows, per-cycle rows, carriers, cycles).
    With several EARFCNs the radio hops: a cycle line starts with "E<earfcn> #n"; the NEW PCI / result lines
    printed just before it belong to that cycle's carrier, """
    ok, path = _running_or_recent(sup, "lte_track")
    if not ok:
        return None
    single = [None]
    by, cyc_rows, pending, carriers = {}, [], [], []
    cur = [None]
    ncyc = {}

    def row(e, pci):
        k = (str(e), pci)
        a = by.get(k)
        if a is None:
            mhz, band = _lte_mhz(e)
            a = by[k] = {"earfcn": str(e), "mhz": mhz, "band": band, "pci": pci, "cat": "none",
                         "result": "not decoded", "cell_id": "", "operator": "", "enb": "", "sector": "",
                         "tac": "", "strength": "", "how": "", "seen": 0, "dec_s": "",
                         "chk_s": ""}
        return a

    def apply(e, ev):
        kind, m, secs = ev
        if kind in ("dec", "line") and secs:
            a = row(e, int(m.group(1)))
            if kind == "dec" or a["cat"] != "ok":         # keep the time of the decode that identified it
                a["dec_s"] = secs
        if kind == "new":
            a = row(e, int(m.group(1)))
            a["strength"], a["how"] = m.group(2), m.group(3)
        elif kind == "dec":
            a = row(e, int(m.group(1)))
            a["cat"], a["result"] = "ok", "decoded"
            a["cell_id"], a["enb"], a["sector"], a["tac"] = (m.group(2), m.group(3) or "", m.group(4) or "",
                                                             m.group(5) or "")
            a["operator"] = "%s %s-%s" % (m.group(6).strip(), m.group(7), m.group(8))
        elif kind == "line":
            a = row(e, int(m.group(1)))
            if a["cat"] != "ok":
                cat, _label = _cat_of(m.group(2))
                a["cat"], a["result"] = cat, m.group(2).strip()
            a["how"] = a["how"] or m.group(3)

    for line in _this_run(DB.tail(path, 3000)):
        line = _ANSI.sub("", line)
        mh = _RE_TRK_HEAD.search(line)
        if mh:
            single[0] = mh.group(1)
            carriers = [mh.group(1)]
            continue
        mh = _RE_TRK_HEADM.search(line)
        if mh:
            carriers = mh.group(1).split()
            continue
        mc = _RE_TRK_CYC.search(line)
        if mc:
            e = mc.group(2) or single[0] or (carriers[0] if carriers else "?")
            cur[0] = e
            for ev in pending:
                apply(e, ev)
            pending = []
            ncyc[e] = max(ncyc.get(e, 0), int(mc.group(3)))
            heard = re.findall(r"PCI (\d+) (.*?) \[([^\]]+)\]", mc.group(7))
            for pci, _lab, st in heard:
                a = row(e, int(pci))
                a["seen"] += 1
                if st != "sector":
                    a["strength"] = st
                if mc.group(9) == "quick check":
                    a["chk_s"] = mc.group(4)
            cyc_rows.append({"cat": "ok" if heard else "empty", "t": mc.group(1), "earfcn": e, "cycle": mc.group(3),
                             "secs": mc.group(4), "gain": mc.group(5), "level": mc.group(6),
                             "cells": ", ".join("%s [%s]" % (p, st) for p, _l, st in heard) or "none heard",
                             "mode": (mc.group(9) or "") + (" + full recording" if mc.group(12) else ""),
                             "rec_s": mc.group(8) or "", "chk_s": mc.group(10) or "", "dec_s": mc.group(11) or "",
                             "air": (mc.group(13) + "%") if mc.group(13) else ""})
            continue
        m = _RE_TRK_NEW.search(line)
        if m:
            pending.append(("new", m, None))
            continue
        ds = _RE_DEC_SECS.search(line)
        ds = ds.group(1) if ds else None
        m = _RE_DECODED.search(line)
        if m:
            pending.append(("dec", m, ds))
            continue
        m = _RE_TRK_LINE.search(line)
        if m and "decoded  Cell ID" not in line:
            pending.append(("line", m, ds))
    for ev in pending:                                     # output after the last cycle line
        apply(cur[0] or single[0] or (carriers[0] if carriers else "?"), ev)
    return by, cyc_rows, carriers, ncyc


def _lte_track_attempts(sup):
    p = _lte_track_parse(sup)
    if not p or not p[0]:
        return None
    by, _cyc, carriers, ncyc = p
    atts = [by[k] for k in sorted(by, key=lambda k: (int(k[0]) if k[0].isdigit() else 0, k[1]))]
    for a in atts:
        a["heard"] = "%d/%d" % (a["seen"], ncyc.get(a["earfcn"], 0)) if ncyc.get(a["earfcn"]) else ""
    label = "%s  (EARFCN %s, %s cycles)" % (
        TOOLBYK["lte_track"]["label"], " + ".join(carriers) or "?",
        " + ".join(str(ncyc.get(c, 0)) for c in carriers) or "0")
    cols = [("EARFCN", "earfcn"), ("MHz", "mhz"), ("Band", "band"), ("PCI", "pci"), ("Result", "result"),
            ("Cell ID", "cell_id"), ("Operator", "operator"), ("eNB", "enb"), ("Sector", "sector"),
            ("TAC", "tac"), ("Strength", "strength"), ("Heard", "heard"), ("Decode s", "dec_s"),
            ("Still-there check s", "chk_s"), ("Found by", "how")]
    return _finish(atts[::-1], cols, label)


def _lte_track_log(sup):
    p = _lte_track_parse(sup)
    if not p or not p[1]:
        return None
    cols = [("Time", "t"), ("EARFCN", "earfcn"), ("Cycle", "cycle"), ("Total s", "secs"), ("Record s", "rec_s"),
            ("Check/search s", "chk_s"), ("Decode s", "dec_s"), ("Gain", "gain"), ("Level", "level"),
            ("How", "mode"), ("Air covered", "air"), ("Cells heard [strength]", "cells")]
    return _log_table(p[1], cols, "LTE track carrier - every cycle (newest first)")


def _log_table(rows, cols, label, keep=300):
    out = [{"cat": a.get("cat", "empty"), "vals": [a.get(src, "") for _l, src in cols]} for a in rows[-keep:][::-1]]
    return {"label": label, "cols": [c[0] for c in cols], "rows": out, "log": True, "total": len(rows)}


# ---- GSM track cell (camp on one ARFCN): the cell(s) on it, with the live decode-rate stats ----
_RE_GTRK_HEAD = re.compile(r"Tracking ARFCN (\d+) \(([\d.]+) MHz\)")
_RE_GTRK_CELL = re.compile(r"(?:([\d.]+)s\s+)?ARFCN\s+(\d+)\s+([\d.]+) MHz\s+Cell ID\s+(\d+)\s+LAC\s+(\d+)"
                           r"\s+(\S+)\s+(\d{3})-(\d{2,3})\s+power\s+(\S+)")
_RE_GTRK_STATS = re.compile(r"(\d+) decoded, (\d+) missed \(([\d.]+)% caught\), longest gap ([\d.]+) s, restarts (\d+)")


_RE_GTRK_HEADM = re.compile(r"GSM tracking\s+\d+ ARFCNs: ([\d ]+)")
_RE_GTRK_VISIT = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+#(\d+) ARFCN (\d+)\s+([\d.]+)s\s+(quick check|full decode): (.*)$")


def _gsm_track_parse(sup):
    ok, path = _running_or_recent(sup, "gsm_track")
    if not ok:
        return None
    arfcns, mhz, stats = [], {}, [""]
    by, log = {}, []
    visits = {}
    for line in _this_run(DB.tail(path, 3000)):
        line = _ANSI.sub("", line)
        mh = _RE_GTRK_HEAD.search(line)
        if mh:
            arfcns, mhz[mh.group(1)] = [mh.group(1)], mh.group(2)
            continue
        mh = _RE_GTRK_HEADM.search(line)
        if mh:
            arfcns = mh.group(1).split()
            continue
        ms = _RE_GTRK_STATS.search(line)
        if ms:
            stats[0] = "%s decoded, %s missed, %s%% caught, longest gap %ss, %s restart(s)" % (
                ms.group(1), ms.group(2), ms.group(3), ms.group(4), ms.group(5))
        mv = _RE_GTRK_VISIT.search(line)
        if mv:
            v = visits.setdefault(mv.group(3), {"n": 0, "sync": 0, "dec_s": "", "chk_s": ""})
            v["n"] = max(v["n"], int(mv.group(2)))
            res = mv.group(6).strip()
            if res != "NO SYNC":
                v["sync"] += 1
                v["dec_s" if mv.group(5) == "full decode" else "chk_s"] = mv.group(4)
            log.append({"t": mv.group(1), "arfcn": mv.group(3), "visit": mv.group(2), "secs": mv.group(4),
                        "how": mv.group(5), "result": res,
                        "cat": "ok" if res.startswith("Cell ID") else ("part" if res.startswith("synced") else "none")})
            continue
        mc = _RE_GTRK_CELL.search(line)
        if mc:
            cid = mc.group(4)
            key = (mc.group(2), cid)
            mhz[mc.group(2)] = mc.group(3)
            a = by.get(key)
            if a is None:
                a = by[key] = {"arfcn": mc.group(2), "mhz": mc.group(3), "cell_id": cid, "lac": mc.group(5),
                               "operator": "%s %s-%s" % (mc.group(6), mc.group(7), mc.group(8)),
                               "power": "", "gap": "", "decodes": 0, "cat": "ok", "result": "decoded"}
            a["decodes"] += 1
            a["power"] = mc.group(9)
            if mc.group(1):
                a["gap"] = mc.group(1)
            if not arfcns or len(arfcns) == 1:            # single-channel mode: every decode is a log row
                log.append({"t": line[:8], "arfcn": mc.group(2), "visit": "", "secs": mc.group(1) or "",
                            "how": "continuous", "result": "Cell ID %s LAC %s %s power %s" % (
                                cid, mc.group(5), a["operator"], mc.group(9)), "cat": "ok"})
    return arfcns, mhz, stats[0], by, log, visits


def _gsm_track_attempts(sup):
    p = _gsm_track_parse(sup)
    if not p:
        return None
    arfcns, mhz, stats, by, _log, visits = p
    if not by and not arfcns:
        return None
    atts = list(by.values())
    have = {a["arfcn"] for a in atts}
    for x in arfcns:
        if x not in have:
            atts.append({"arfcn": x, "mhz": mhz.get(x, ""), "cell_id": "", "lac": "", "operator": "", "power": "",
                         "gap": "", "decodes": 0, "cat": "empty", "result": "no cell yet"})
    for a in atts:
        v = visits.get(a["arfcn"])
        a["visits"] = "%d synced of %d" % (v["sync"], v["n"]) if v else ""
        a["dec_s"], a["chk_s"] = (v["dec_s"], v["chk_s"]) if v else (a.get("gap", ""), "")
    label = "%s  (ARFCN %s%s)" % (TOOLBYK["gsm_track"]["label"], " + ".join(arfcns) or "?",
                                  " - " + stats if stats else "")
    cols = [("ARFCN", "arfcn"), ("MHz", "mhz"), ("Cell ID", "cell_id"), ("Operator", "operator"),
            ("LAC", "lac"), ("Power", "power"), ("Decodes", "decodes"), ("Visits", "visits"),
            ("Decode s", "dec_s"), ("Still-there check s", "chk_s"), ("Last gap s", "gap")]
    return _finish(sorted(atts, key=lambda a: int(a["arfcn"]) if a["arfcn"].isdigit() else 0)[::-1], cols, label)


def _gsm_track_log(sup):
    p = _gsm_track_parse(sup)
    if not p or not p[4]:
        return None
    cols = [("Time", "t"), ("ARFCN", "arfcn"), ("Visit", "visit"), ("Took s (check or decode)", "secs"),
            ("How", "how"), ("Result", "result")]
    return _log_table(p[4], cols, "GSM track cell - every visit / decode (newest first)")


# ---- Wi-Fi watch channel (camp on one channel): the devices heard on it ----
_RE_WW_HEAD = re.compile(r"Watching (\S+) GHz channel (\d+) \((\d+) MHz\)")
_RE_WW_HEADM = re.compile(r"Watching (\d+) channels \(([\d ]+)\)|Watching network \"(.*)\"")
_RE_WW_READ = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+read #(\d+)\s+(\S+) GHz ch (\d+)\s+([\d.]+)s\s+(\d+) frames\s+(\d+) new devices?\s+(\d+) devices?(.*)$")
_RE_WW_COUNT = re.compile(r"channel \d+(?: - final)?\s*-\s*(\d+) devices?, (\d+) frames")


def _wifi_watch_attempts(sup):
    ok, path = _running_or_recent(sup, "wifi_watch")
    if not ok:
        return None
    band, chan, mhz, count = [""], [""], [""], [""]
    cols, rows = [None], [None]
    tables = [None]

    for raw in _this_run(DB.tail(path, 1500)):
        line = _ANSI.sub("", raw)
        mh = _RE_WW_HEAD.search(line)
        if mh:
            band[0], chan[0], mhz[0] = mh.group(1), mh.group(2), mh.group(3)
        mh = _RE_WW_HEADM.search(line)
        if mh:
            if mh.group(2):
                chs = mh.group(2).split()
                chan[0] = " ".join(chs) if len(chs) <= 6 else "%d channels" % len(chs)
            else:
                chan[0] = 'finding "%s"' % mh.group(3)
        mco = _RE_WW_COUNT.search(line)
        if mco:
            count[0] = "%s devices, %s frames" % (mco.group(1), mco.group(2))
        if line.strip().startswith("|"):
            fields = [f.strip() for f in line.strip().strip("|").split("|")]
            if "MAC" in fields and "role" in fields:
                cols[0], rows[0] = fields, []
            elif cols[0] is not None and len(fields) == len(cols[0]):
                rows[0].append(dict(zip(cols[0], fields)))
        elif cols[0] is not None and not line.strip().startswith("+"):
            tables[0] = (cols[0], rows[0])            # keep the newest finished device table
            cols[0], rows[0] = None, None
    if cols[0] is not None and rows[0]:
        tables[0] = (cols[0], rows[0])
    if not tables[0] and not chan[0]:
        return None

    atts = []
    for d in (tables[0][1] if tables[0] else []):
        role = d.get("role", "")
        cat = "ok" if role.upper() == "AP" else ("part" if (d.get("sent") or d.get("recv")) else "none")
        atts.append({"mac": d.get("MAC", ""), "role": role, "who": d.get("who", ""), "ch": d.get("ch", chan[0]),
                     "sent": d.get("sent", ""),
                     "recv": d.get("recv", ""), "snr": d.get("SNR", ""), "net": d.get("on network", ""),
                     "cat": cat, "result": role or "device"})
    if not atts:
        atts = [{"mac": "", "role": "", "who": "", "ch": "", "sent": "", "recv": "", "snr": "", "net": "",
                 "cat": "empty", "result": "nothing heard yet"}]
    label = "%s  (channel %s%s%s)" % (TOOLBYK["wifi_watch"]["label"], chan[0] or "?",
                                      ", %s GHz" % band[0] if band[0] else "", " - " + count[0] if count[0] else "")
    colz = [("MAC", "mac"), ("Role", "role"), ("Talks to", "who"), ("Ch", "ch"), ("Sent", "sent"), ("Recv", "recv"),
            ("SNR", "snr"), ("On network", "net"), ("Result", "result")]
    out = _finish(atts, colz, label)
    out["wifi_ch"], out["wifi_band"] = chan[0], band[0]        # so each device row can get a DF button
    return out


_RE_NTRK_HEAD = re.compile(r"5G tracking\s+NR-ARFCN (\d+)\s+([\d.]+) MHz")
_RE_NTRK_HEADM = re.compile(r"5G tracking\s+\d+ carriers: NR-ARFCN ([\d ]+)")
_RE_NTRK_CYC = re.compile(r"^(\d\d:\d\d:\d\d)\S*\s+N(\d+)\s+#(\d+)\s+([\d.]+)s\s+gain\s+(\S+)\s+(quick check|full decode)\s+(.*?)\s*(?:\((?:full decode ([\d.]+)s|record ([\d.]+)s, check ([\d.]+)s)\))?\s*$")


def _nr_track_parse(sup):
    ok, path = _running_or_recent(sup, "nr_track")
    if not ok:
        return None
    carriers, by, log, cur, visits = [], {}, [], [None], {}
    for line in _this_run(DB.tail(path, 3000)):
        line = _ANSI.sub("", line)
        m = _RE_NTRK_HEAD.search(line)
        if m:
            carriers = [m.group(1)]
            continue
        m = _RE_NTRK_HEADM.search(line)
        if m:
            carriers = m.group(1).split()
            continue
        m = _RE_NTRK_CYC.search(line)
        if m:
            a_ = m.group(2)
            cur[0] = a_
            visits[a_] = max(visits.get(a_, 0), int(m.group(3)))
            heard = re.findall(r"PCI (\d+) (.*?) \[([^\]]+)\]", m.group(7))
            for pci, lab, info in heard:
                k = (a_, int(pci))
                r = by.setdefault(k, {"arfcn": a_, "pci": int(pci), "result": "", "beams": "", "snr": "", "seen": 0,
                                      "cat": "part", "dec_s": "", "chk_s": ""})
                r["seen"] += 1
                if m.group(6) == "full decode":
                    r["dec_s"] = m.group(4)
                else:
                    r["chk_s"] = m.group(4)
                if lab.startswith("NCI"):
                    r["result"], r["cat"] = lab, "ok"
                elif not r["result"].startswith("NCI"):
                    r["result"] = lab
                mb = re.search(r"(\d+) beams", info)
                ms = re.search(r"SNR ([\d.-]+)", info)
                if mb:
                    r["beams"] = mb.group(1)
                if ms:
                    r["snr"] = ms.group(1)
            log.append({"t": m.group(1), "arfcn": a_, "cycle": m.group(3), "secs": m.group(4), "gain": m.group(5),
                        "how": m.group(6), "cells": ", ".join("%s [%s]" % (p, i) for p, _l, i in heard) or "none heard",
                        "rec_s": m.group(9) or "", "chk_s": m.group(10) or "", "dec_s": m.group(8) or "",
                        "cat": "ok" if heard else "empty"})
            continue
    return carriers, by, log, visits


def _nr_track_attempts(sup):
    p = _nr_track_parse(sup)
    if not p or not (p[1] or p[0]):
        return None
    carriers, by, _log, visits = p
    atts = []
    for k in sorted(by):
        r = by[k]
        r["mhz"] = "%.2f" % _nr_mhz(r["arfcn"])
        r["heard"] = "%d/%d" % (r["seen"], visits.get(r["arfcn"], 0))
        atts.append(r)
    if not atts:
        atts = [{"arfcn": " + ".join(carriers), "cat": "empty", "result": "nothing heard yet"}]
    label = "%s  (NR-ARFCN %s, %s visits)" % (TOOLBYK["nr_track"]["label"], " + ".join(carriers) or "?",
                                             " + ".join(str(visits.get(c, 0)) for c in carriers) or "0")
    cols = [("NR-ARFCN", "arfcn"), ("MHz", "mhz"), ("PCI", "pci"), ("Result", "result"), ("Beams", "beams"),
            ("SNR", "snr"), ("Heard", "heard"), ("Decode s", "dec_s"), ("Still-there check s", "chk_s")]
    return _finish(atts[::-1], cols, label)


def _nr_mhz(arfcn):
    try:
        import df_blade as D
        return D.nr_arfcn_to_mhz(int(arfcn))
    except Exception:                                       # noqa: BLE001
        return 0.0


def _nr_track_log(sup):
    p = _nr_track_parse(sup)
    if not p or not p[2]:
        return None
    cols = [("Time", "t"), ("NR-ARFCN", "arfcn"), ("Cycle", "cycle"), ("Total s", "secs"), ("Record s", "rec_s"),
            ("Check s", "chk_s"), ("Decode s", "dec_s"), ("Gain", "gain"), ("How", "how"),
            ("Cells heard [beams, SNR]", "cells")]
    return _log_table(p[2], cols, "5G track - every cycle (newest first)")


def _wifi_watch_log(sup):
    ok, path = _running_or_recent(sup, "wifi_watch")
    if not ok:
        return None
    rows = []
    for raw in _this_run(DB.tail(path, 3000)):
        m = _RE_WW_READ.search(_ANSI.sub("", raw))
        if m:
            rows.append({"t": m.group(1), "read": m.group(2), "ch": "%s (%s GHz)" % (m.group(4), m.group(3)),
                         "secs": m.group(5), "frames": m.group(6), "new": m.group(7), "devs": m.group(8),
                         "cat": "ok" if int(m.group(6)) else "empty"})
    if not rows:
        return None
    cols = [("Time", "t"), ("Read", "read"), ("Channel", "ch"), ("Took s", "secs"), ("Frames", "frames"),
            ("New devices", "new"), ("Devices", "devs")]
    return _log_table(rows, cols, "Wi-Fi watch - every read (newest first)")


# ---- Modem + SDR compare: one row per cell either side found, from the "found by either" tables ----
_RE_CMP_COUNT = re.compile(r"both:\s*(\d+).*?neither decoded:\s*(\d+)")


def _nd(v):
    v = (v or "").strip()
    return "" if v in ("", "-") else v


def _compare_attempts(sup, tool):
    ok, path = _running_or_recent(sup, tool)
    if not ok:
        return None
    lines = _this_run(DB.tail(path, 2500))
    # compare_scan reprints a pipe table each pass; keep the newest table of each shape (LTE vs GSM header).
    tables, cols, rows, summary = {}, [None], [None], [""]

    def flush():
        if cols[0] is not None:
            tables[tuple(cols[0])] = rows[0]
        cols[0], rows[0] = None, None

    for raw in lines:
        line = _ANSI.sub("", raw)
        mcnt = _RE_CMP_COUNT.search(line)
        if mcnt:
            summary[0] = line.strip()
        if line.strip().startswith("|"):
            fields = [f.strip() for f in line.strip().strip("|").split("|")]
            if "Result" in fields and ("EARFCN" in fields or "ARFCN" in fields):
                flush()
                cols[0], rows[0] = fields, []
            elif cols[0] is not None and len(fields) == len(cols[0]):
                rows[0].append(dict(zip(cols[0], fields)))
        elif cols[0] is not None and not line.strip().startswith("+"):
            flush()
    flush()
    if not tables:
        return None

    atts = []
    for cset, drows in tables.items():
        is_gsm = "ARFCN" in cset
        for d in drows:
            res = d.get("Result", "")
            cat = "ok" if res == "both" else ("none" if "neither" in res else ("empty" if not res else "part"))
            atts.append({"tech": "2G" if is_gsm else "4G",
                         "chan": _nd(d.get("ARFCN") or d.get("EARFCN")), "band": _nd(d.get("Band")),
                         "pci": _nd(d.get("PCI")), "operator": _nd(d.get("Operator")),
                         "mcid": _nd(d.get("Modem Cell ID")), "scid": _nd(d.get("SDR Cell ID")),
                         "enb": _nd(d.get("eNB")), "sector": _nd(d.get("Sector")),
                         "tac": _nd(d.get("TAC")), "lac": _nd(d.get("LAC")),
                         "sig": _nd(d.get("Modem RSRP") or d.get("Modem RSSI") or d.get("RSRP") or d.get("RSSI")),
                         "sdrsig": _nd(d.get("SDR level") or d.get("SDR power")),
                         "mseen": _nd(d.get("Modem seen")), "sseen": _nd(d.get("SDR seen")),
                         "dms": _nd(d.get("SDR decode ms")),
                         "result": res, "cat": cat})
    label = TOOLBYK[tool]["label"] + (("  (" + summary[0] + ")") if summary[0] else "")
    cols_out = [("Tech", "tech"), ("Chan", "chan"), ("Band", "band"), ("PCI", "pci"), ("Operator", "operator"),
                ("Modem Cell ID", "mcid"), ("SDR Cell ID", "scid"), ("eNB", "enb"), ("Sector", "sector"),
                ("TAC", "tac"), ("LAC", "lac"), ("Modem RSRP/RSSI", "sig"), ("SDR power", "sdrsig"),
                ("Modem seen", "mseen"), ("SDR seen", "sseen"), ("SDR decode ms", "dms"), ("Result", "result")]
    return _finish(atts, cols_out, label)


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


# ---- Modem timing: how long the modem takes to scan each band, and what it finds ----
def _modem_timing_attempts(sup):
    ok, path = _running_or_recent(sup, "modem_timing")
    if not ok:
        return None
    cols, rows = [None], [None]
    tables = [None]
    for raw in _this_run(DB.tail(path, 2000)):
        line = _ANSI.sub("", raw)
        if line.strip().startswith("|"):
            fields = [f.strip() for f in line.strip().strip("|").split("|")]
            if "Technology" in fields and "Seconds" in fields:
                cols[0], rows[0] = fields, []
            elif cols[0] is not None and len(fields) == len(cols[0]):
                rows[0].append(dict(zip(cols[0], fields)))
        elif cols[0] is not None and not line.strip().startswith("+"):
            tables[0] = (cols[0], rows[0])
            cols[0], rows[0] = None, None
    if cols[0] is not None and rows[0]:
        tables[0] = (cols[0], rows[0])
    if not tables[0]:
        return None
    atts = []
    for d in tables[0][1]:
        cells = _nd(d.get("Cells"))
        res = d.get("Result", "")
        cat = ("none" if ("error" in res.lower() or "not supported" in res.lower())
               else "ok" if (cells and cells not in ("0", "-")) else "empty")
        atts.append({"tech": _nd(d.get("Technology")), "band": _nd(d.get("Band")), "secs": _nd(d.get("Seconds")),
                     "first": _nd(d.get("First cell at")), "cells": cells, "operators": _nd(d.get("Operators")),
                     "result": res, "cat": cat})
    cols_out = [("Technology", "tech"), ("Band", "band"), ("Seconds", "secs"), ("First cell at", "first"),
                ("Cells", "cells"), ("Operators", "operators"), ("Result", "result")]
    return _finish(atts, cols_out, TOOLBYK["modem_timing"]["label"])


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


def _records(field):
    """Saved field-capture sessions, newest first, each downloadable as one zip."""
    out = []
    try:
        dirs = sorted(glob.glob(os.path.join(field, "records", "*")), key=os.path.getmtime, reverse=True)
    except OSError:
        dirs = []
    for d in dirs[:20]:
        if not os.path.isdir(d):
            continue
        try:
            files = glob.glob(os.path.join(d, "*"))
            mb = round(sum(os.path.getsize(f) for f in files) / 1e6, 2)
            pcaps = sum(1 for f in files if ".pcap" in f)
            iq = sum(1 for f in files if f.endswith(".sigmf-data") or f.endswith(".cf32"))
            terms = sum(1 for f in files if os.path.basename(f).startswith("terminal_"))
            out.append({"name": os.path.basename(d), "mb": mb, "files": len(files), "pcaps": pcaps,
                        "iq": iq, "terminals": terms, "age": round(time.time() - os.path.getmtime(d))})
        except OSError:
            continue
    return out


def _safe_label(s):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", (s or "").strip()).strip("_")
    return s[:48] or "capture"


def rec_start(field, label):
    label = _safe_label(label)
    d = os.path.join(field, "records", "%s_%s" % (label, time.strftime("%Y%m%d_%H%M%S")))
    try:
        os.makedirs(d, exist_ok=True)
    except OSError as e:
        return "could not start recording: %s" % e
    REC.update(on=True, dir=d, label=label, started=time.time(), pcaps=set(), iq=set(), rows=0, logstart={})
    try:
        with open(os.path.join(d, "session.json"), "w") as fh:
            json.dump({"label": label, "started": C.utc_iso(), "host": socket.gethostname()}, fh)
    except OSError:
        pass
    return "recording to records/%s" % os.path.basename(d)


def rec_stop():
    d, label, rows, started = REC["dir"], REC["label"], REC["rows"], REC["started"]
    pcaps = sorted(REC["pcaps"])
    iq = sorted(REC["iq"])
    logstart = dict(REC["logstart"])
    REC.update(on=False, dir=None, label="", started=0.0, pcaps=set(), iq=set(), rows=0, logstart={})
    if not d:
        return "not recording"
    # save each used tool's terminal for the session window (from where we first saw it running to now)
    terminals = []
    for k, (p, off) in logstart.items():
        try:
            sz = os.path.getsize(p)
            with open(p, "rb") as src:
                src.seek(min(off, sz))
                data = src.read()
            if data.strip():
                with open(os.path.join(d, "terminal_%s.log" % k), "wb") as out:
                    out.write(data)
                terminals.append(k)
        except OSError:
            pass
    try:
        with open(os.path.join(d, "session.json"), "w") as fh:
            json.dump({"label": label, "stopped": C.utc_iso(), "duration_s": round(time.time() - started),
                       "snapshots": rows, "pcaps": [os.path.basename(p) for p in pcaps],
                       "iq": [os.path.basename(p) for p in iq],
                       "terminals": sorted(terminals), "host": socket.gethostname()}, fh, indent=1)
    except OSError:
        pass
    return "saved recording records/%s (%d snapshots, %d pcap(s), %d IQ, %d terminal(s))" % (
        os.path.basename(d), rows, len(pcaps), len(iq), len(terminals))


def _record_snapshot(state, field):
    """While recording: append the whole-machine stats and the live results/timings each poll, and pull in any
    pcap the tools have just written so one named folder holds everything captured at this spot."""
    d = REC["dir"]
    s = state["sys"]
    try:
        stats = os.path.join(d, "stats.csv")
        new = not os.path.exists(stats)
        with open(stats, "a") as fh:
            if new:
                fh.write("utc,cpu_all_cores_pct,cpu_whole_pc_pct,sdr_cpu_pct,load_1m,"
                         "mem_used_mb,mem_total_mb,cpu_temp_c,disk_free_gb\n")
            fh.write("%s,%s,%s,%s,%s,%s,%s,%s,%s\n" % (
                C.utc_iso(), s.get("cpu_total"), s.get("cpu"), s.get("sdr_cpu"), s.get("load"),
                s.get("mem_used"), s.get("mem_total"), s.get("temp"), s.get("disk_free_gb")))
        # everything on the page this poll: per-tool results tables, the modem+SDR cell/DF target list, DF
        # bearing, timings, and which tools are running - one JSON object per poll.
        with open(os.path.join(d, "results.jsonl"), "a") as fh:
            fh.write(json.dumps({"utc": C.utc_iso(), "sys": s, "attempts": state.get("attempts"),
                                 "cells": state.get("cells"), "results": state.get("results"),
                                 "df": state.get("df"), "df_mode": state.get("df_mode"),
                                 "timings": state.get("timings"),
                                 "running": [k for k, v in state["jobs"].items() if v.get("running")]}) + "\n")
        REC["rows"] += 1
    except OSError:
        pass
    # note each tool's log position the first time we see it running this session, so at stop we can save the
    # slice of its terminal produced during the recording (the exact output of the tools used in this session).
    try:
        logdir = os.path.join(field, "dashboard_logs")
        for k, v in state["jobs"].items():
            if v.get("running") and k not in REC["logstart"]:
                p = os.path.join(logdir, "%s.log" % k)
                try:
                    REC["logstart"][k] = [p, os.path.getsize(p)]
                except OSError:
                    REC["logstart"][k] = [p, 0]
    except (OSError, KeyError):
        pass
    # tag every pcap written since recording began into the session folder (hard link, falls back to copy)
    try:
        for p in glob.glob(os.path.join(field, "pcap", "*.pcap*")):
            if p in REC["pcaps"] or os.path.getmtime(p) < REC["started"] - 2:
                continue
            dest = os.path.join(d, "%s_%s" % (REC["label"], os.path.basename(p)))
            try:
                if not os.path.exists(dest):
                    os.link(p, dest)
            except OSError:
                shutil.copy2(p, dest)
            REC["pcaps"].add(p)
    except OSError:
        pass
    # pull in the raw IQ the tools saved (~/field/iq, SigMF .sigmf-data/.sigmf-meta, or .cf32) since recording
    # began - the ground-truth samples for every target, so a capture can be re-decoded and the phase re-checked.
    # IQ only lands here when a tool's "save IQ" is on, so this is automatically opt-in. Hard link (no copy cost).
    try:
        iqfiles = glob.glob(os.path.join(field, "iq", "**", "*.sigmf-*"), recursive=True)
        iqfiles += glob.glob(os.path.join(field, "iq", "**", "*.cf32"), recursive=True)
        for p in iqfiles:
            if p in REC["iq"] or os.path.getmtime(p) < REC["started"] - 2:
                continue
            dest = os.path.join(d, "%s_%s" % (REC["label"], os.path.basename(p)))
            try:
                if not os.path.exists(dest):
                    os.link(p, dest)
            except OSError:
                shutil.copy2(p, dest)
            REC["iq"].add(p)
    except OSError:
        pass


# ---------------------------------------------------------------------------------------------- the web layer
PAGE = """<!doctype html><html><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<title>FBS field dashboard</title><style>
:root{color-scheme:dark;--bg:#0b0f14;--panel:#121820;--panel2:#0f141b;--line:#232c37;--line2:#1a222c;--text:#e6edf3;--mute:#8b98a5;
 --acc:#3b8eea;--acc2:#1f6feb;--ok:#3fb950;--warn:#d29922;--bad:#f85149;--g2:#a371f7;--g4:#3b8eea;--g5:#2bb3a3;--wf:#e0823d}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:#58a6ff}
/* ---- header ---- */
header{position:sticky;top:0;z-index:10;background:rgba(18,24,32,.96);backdrop-filter:blur(6px);border-bottom:1px solid var(--line);
 padding:8px 18px;display:flex;gap:14px;align-items:center;flex-wrap:wrap}
header h1{font-size:16px;margin:0;font-weight:700;letter-spacing:.01em;display:flex;align-items:center;gap:8px}
header h1 .logo{width:22px;height:22px;border-radius:6px;background:linear-gradient(135deg,#1f6feb,#2bb3a3);display:inline-block}
.pills{display:flex;gap:6px;flex-wrap:wrap}
.pill2{font-size:12px;border:1px solid var(--line);border-radius:999px;padding:2px 10px;color:var(--mute);display:inline-flex;gap:6px;align-items:center;white-space:nowrap}
.pill2 i{width:7px;height:7px;border-radius:50%;background:#465260;display:inline-block}
.pill2.on{color:var(--text);border-color:#2b4a33}.pill2.on i{background:var(--ok);box-shadow:0 0 6px var(--ok)}
.pill2.busy{color:var(--text);border-color:#4a3f22}.pill2.busy i{background:var(--warn)}
.hctl{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-left:auto}
.hctl .grp2{display:flex;gap:6px;align-items:center;background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:3px 6px}
.hctl small{color:var(--mute)}
/* ---- layout ---- */
.wrap{padding:16px 18px 40px;max-width:1680px;margin:0 auto;display:grid;gap:16px;grid-template-columns:minmax(0,1fr) 360px;align-items:start}
.col{display:grid;gap:16px;min-width:0}
.full{grid-column:1/-1}
@media(max-width:1180px){.wrap{grid-template-columns:minmax(0,1fr)}}
@media(max-width:600px){.wrap{padding:12px 16px 30px}header{padding:8px 16px}.hctl{margin-left:0}.jobrow{grid-template-columns:minmax(0,1fr)}.jobrow small{grid-column:1}.hero svg{width:100%;height:auto}}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;min-width:0}
.card>h2,.sect>summary{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:#9fb0c0;margin:0 0 10px;font-weight:700;display:flex;align-items:center;gap:8px}
.card>h2 .sub,.sect>summary .sub{text-transform:none;letter-spacing:0;font-weight:400;color:var(--mute);font-size:12px}
.card>h2 .right,.sect>summary .right{margin-left:auto;display:flex;gap:6px;align-items:center;text-transform:none;letter-spacing:0;font-weight:400}
.num{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:6px;background:#1c2733;color:#9fc3ea;font-size:11px}
details.sect{min-width:0;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:12px 16px}
details.sect>summary{cursor:pointer;list-style:none;margin:0}details.sect>summary::-webkit-details-marker{display:none}
details.sect>summary::before{content:"▸";color:var(--mute);font-size:12px;width:10px}details.sect[open]>summary::before{content:"▾"}
details.sect[open]>summary{margin-bottom:12px}
details.help{margin-top:8px}details.help>summary{cursor:pointer;color:var(--mute);font-size:12px;list-style:none}
details.help>summary::before{content:"ⓘ ";}details.help>summary::-webkit-details-marker{display:none}
details.help>div{margin-top:6px;color:#adbac7;font-size:12.5px;background:var(--panel2);border:1px solid var(--line2);border-radius:8px;padding:8px 10px}
/* ---- controls ---- */
button{font:inherit;font-size:13px;color:var(--text);background:#1b232d;border:1px solid var(--line);border-radius:8px;padding:5px 11px;cursor:pointer;white-space:nowrap}
button:hover{border-color:#5b6b7b}button.on{background:#1f6f3a;border-color:#2ea043}button.df{padding:3px 10px;font-size:12px;background:#15304f;border-color:#1f4f85}
button.df:hover{background:#1f6feb}button.primary{background:var(--acc2);border-color:var(--acc2)}button.primary.on{background:#1f6f3a;border-color:#2ea043}
button.danger{background:#5a1717;border-color:#b62324}button.ghost{background:transparent}
input,select{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:7px;padding:4px 8px;font:inherit;font-size:13px}
input:focus,select:focus{outline:none;border-color:var(--acc)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
small,.grey{color:var(--mute)}.green{color:var(--ok)}.yellow{color:var(--warn)}.red{color:var(--bad)}
.stat{display:flex;justify-content:space-between;gap:10px;font-variant-numeric:tabular-nums;padding:2px 0}
.bar{height:6px;background:#1c242e;border-radius:4px;overflow:hidden;margin:2px 0 8px}
.bar>i{display:block;height:100%;background:var(--acc)}.bar>i.hot{background:var(--bad)}.bar>i.warm{background:var(--warn)}
/* ---- tables ---- */
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;font-size:13px}
th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line2);white-space:nowrap}
th{color:var(--mute);font-weight:600;font-size:12px;position:sticky;top:0;background:var(--panel)}
tbody tr:hover{background:#151d27}
tr.tgt{background:#13263d}tr.tgt td:first-child{box-shadow:inset 3px 0 0 var(--acc)}
.tbox{overflow:auto;border:1px solid var(--line2);border-radius:8px}
td .pill{font-size:11px;padding:1px 8px;border-radius:999px;font-weight:600}
.pill.ok{background:#16351f;color:var(--ok)}.pill.part{background:#3a311a;color:var(--warn)}.pill.none{background:#1f2730;color:var(--mute)}.pill.empty{background:#161c23;color:#6e7681}
.tech{display:inline-block;min-width:28px;text-align:center;font-size:11px;font-weight:700;border-radius:5px;padding:1px 5px;color:#fff}
.tech.t2{background:#5b3d99}.tech.t4{background:#1f5fae}.tech.t5{background:#1d7f74}.tech.tw{background:#9a5420}
.chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0 0 10px}
.chip{font-size:12px;color:#adbac7;background:var(--panel2);border:1px solid var(--line);border-radius:999px;padding:3px 12px;cursor:pointer;user-select:none}
.chip:hover{border-color:#5b6b7b}.chip.on{background:var(--acc2);border-color:var(--acc2);color:#fff}
/* ---- DF hero ---- */
.dfhead{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:10px}
.dftarget{font-size:15px;font-weight:700}
.hero{display:grid;grid-template-columns:260px 1fr;gap:18px;align-items:center;background:var(--panel2);border:1px solid var(--line2);border-radius:12px;padding:12px 16px;margin:8px 0}
@media(max-width:700px){.hero{grid-template-columns:1fr}}
.big{font-size:44px;font-weight:800;font-variant-numeric:tabular-nums;line-height:1}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-top:8px}
.kpi{background:var(--panel);border:1px solid var(--line2);border-radius:8px;padding:6px 10px}
.kpi b{display:block;font-size:16px;font-variant-numeric:tabular-nums}.kpi span{font-size:11px;color:var(--mute)}
.meter{height:8px;background:#1c242e;border-radius:4px;overflow:hidden;width:180px;display:inline-block;vertical-align:middle}
.meter>i{display:block;height:100%}
.warnbox{background:#3a2a10;border:1px solid #6b4e17;color:#f0c674;border-radius:8px;padding:8px 12px;margin:6px 0}
.empty{padding:22px;text-align:center;color:var(--mute);border:1px dashed var(--line);border-radius:10px}
.dial{font-family:ui-monospace,monospace;color:var(--mute)}
/* ---- tools ---- */
.toolgrid{display:grid;gap:14px 22px;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));align-items:start}.toolgroup{margin:0;min-width:0}
.toolgroup>.gh{color:#9fc3ea;font-size:11px;text-transform:uppercase;letter-spacing:.06em;font-weight:700;margin:0 0 6px;padding-bottom:4px;border-bottom:1px solid var(--line2)}
.jobrow{display:grid;grid-template-columns:165px minmax(0,1fr);gap:6px 8px;align-items:start;margin-bottom:7px}
.jobrow button{width:100%;text-align:left;white-space:normal;line-height:1.25}
.jobrow .jopts{display:flex;gap:6px;flex-wrap:wrap;align-items:center;min-width:0}
.jobrow .tgtin{flex:1;min-width:110px}.optin{width:70px}
label.opt{display:inline-flex;gap:4px;align-items:center;font-size:12px;color:#adbac7;background:var(--panel2);border:1px solid var(--line);border-radius:6px;padding:2px 7px;cursor:pointer;user-select:none}
label.opt input{margin:0}
.jobrow small{grid-column:2}
/* ---- misc ---- */
pre{margin:0;max-height:150px;overflow:auto;font:12px/1.35 ui-monospace,monospace;color:var(--mute);white-space:pre-wrap}
pre.term{max-height:520px;background:#05080c;border:1px solid var(--line);border-radius:8px;padding:10px;color:#c9d1d9;white-space:pre}
.jobs{display:flex;gap:6px;flex-wrap:wrap}
a.dl{color:#58a6ff;text-decoration:none}a.dl:hover{text-decoration:underline}
.del{color:var(--bad);cursor:pointer;padding:0 4px}
.grid3{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}
.grid3 .tcard{background:var(--panel2);border:1px solid var(--line2);border-radius:8px;padding:8px 10px}
.grid3 .tcard h3{font-size:11px;margin:0 0 6px;color:#9fc3ea;text-transform:uppercase;letter-spacing:.05em}
.grid3 .stat span:last-child{font-weight:600}
tr.lg.empty td{color:#6e7681}tr.lg.none td:last-child{color:var(--bad)}tr.lg.part td:last-child{color:#adbac7}
.rtab{margin:0 0 16px}.rtab:last-child{margin-bottom:0}
.rtab .rh{display:flex;align-items:baseline;gap:8px;margin:0 0 6px}.rtab .rh b{font-size:13px;color:#9fc3ea}
h3.sub{margin:12px 0 6px;color:#9fc3ea;font-size:11px;text-transform:uppercase;letter-spacing:.06em}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:900px){.two{grid-template-columns:1fr}}
#latency .stat{flex-direction:column;gap:0;padding:5px 0;border-bottom:1px solid var(--line2)}#latency .stat:last-child{border:0}
#df h3.sub{text-transform:none;letter-spacing:0;font-size:13px;margin-top:14px}
</style></head><body>
<header>
 <h1><span class=logo></span>FBS field dashboard</h1>
 <div class=pills id=hdrstat></div>
 <span class=grey id=clock></span>
 <div class=hctl>
  <span class=grp2 title="distance between the two antenna elements, in metres - must be under half a wavelength (about 61 mm at 2.4 GHz, 29 mm at 5 GHz, 44 mm at 3.5 GHz)"><small>antenna spacing</small><input id=sp size=4 value="0.18"><small>m</small></span>
  <span class=grp2><input id=reclabel size=13 placeholder="session label"><button id=recbtn onclick="rec()">● record</button><small id=recstat></small></span>
  <button class=danger onclick="ctl('stop_all')">■ STOP ALL</button>
 </div>
</header>
<div class=wrap>
 <div class=col>
  <div class=card><h2><span class=num>1</span>Direction finding <span class=sub>DF source: <b id=dfmode></b></span>
     <span class=right><button class=ghost onclick="ctl('auto')" title="follow the modem's strongest pick again">auto target</button></span></h2>
   <div class="row" style="margin-bottom:6px"><button id=dfbtn class=primary onclick="dfctl()">▶ Direction find</button>
     <small id=dfstat class=grey></small>
     <span class=row style="gap:6px;margin-left:auto" title="how many readings are averaged into the bearing: low = reacts fast while you move, high = steadier when standing still"><small>steadiness</small><input id=dfavg size=2 value="5"><small>1 fast · 8 steady</small></span>
     <span class=row style="gap:6px" title="how wide a slice of a 4G cell to capture; auto uses the cell's own bandwidth"><small>4G width</small><input id=dfbw size=4 placeholder="auto"></span></div>
   <div id=df><div class=empty>no target yet - start a modem scan and press <b>DF</b> on a cell below, or give a Wi-Fi device</div></div>
   <details class=help><summary>Wi-Fi device by MAC address</summary><div>
     <div class=row><span>MAC <input id=wfmac size=17 placeholder="aa:bb:cc:dd:ee:ff"></span>
     <span>channel <input id=wfch size=3 placeholder="6"></span>
     <span>band <select id=wfband><option value="2.4">2.4 GHz</option><option value="5">5 GHz</option><option value="6">6 GHz</option></select></span>
     <label class=opt title="continuous: the radio never stops listening; a 2 s rolling buffer is decoded behind it"><input type=checkbox id=wfstream checked>continuous</label>
     <span title="decode processes (the mini PC has 4 cores)">workers <input id=wfworkers size=2 value="4"></span>
     <button class=df onclick="dfwifi(document.getElementById('wfch').value,document.getElementById('wfband').value,document.getElementById('wfmac').value,'')">DF this device</button></div>
     <div style="margin-top:6px">Or press <b>DF</b> on a row of the Wi-Fi tables in Results. The bearing uses <b>only that MAC's frames</b> - every other device on the channel is ignored. Antennas must be closer for Wi-Fi: under ~61 mm at 2.4 GHz, ~29 mm at 5 GHz.</div></div></details>
   <details class=help><summary>Timing &amp; IQ while direction finding</summary><div><div id=dftim class=grid3></div></div></details>
  </div>
  <div class=card><h2><span class=num>2</span>Targets <span class=sub>cells around you, from the modems and the SDR</span></h2>
   <div id=cellnote style="margin-bottom:8px"></div>
   <div id=cellbody>
     <div id=cellf class=chips></div>
     <div class=tbox style="max-height:460px"><table><thead><tr><th>Tech<th title="EARFCN (4G) / ARFCN (2G) / NR-ARFCN (5G)">Channel<th title="PCI (4G/5G) / BSIC (2G)">PCI / BSIC<th>Operator<th>Cell ID<th title="RSRP (4G/5G) / RSSI (2G), dBm">Signal<th>RSRQ<th>Modem seen<th>SDR<th>SDR seen<th></tr></thead><tbody id=cells></tbody></table></div>
     <details class=help><summary>where these come from</summary><div>2G cells come from <b>Modem 2G scan</b>, 4G from <b>Modem scan</b>, 5G from <b>Modem 5G scan</b>. SDR = decoded by the SDR in this session (4G). DF is one-tower for 2G, 4G and 5G: only that cell's own sync signals feed the bearing (BSIC-checked bursts for 2G, the PCI's sync for 4G/5G), so another tower on the same channel is ignored.</div></details></div>
  </div>
 </div>
 <div class=col>
  <div class=card><h2>Mini PC</h2><div id=sys></div></div>
  <div class=card><h2>Speed <span class=sub>capture → decode, live</span></h2><div id=latency></div>
   <details class=help><summary>what the numbers mean</summary><div><b>decode</b> = how long to crack one cell/AP open once captured. While Direction find runs: <b>analysed</b> = share of the air time actually looked at, <b>burst on air → bearing</b> = how far behind real time the bearing is. ms = milliseconds.</div></details></div>
 </div>
 <div class="card full"><h2><span class=num>3</span>Tools <span class=sub>▶ start · ■ stop — leave a box blank for its default (grey text). Only one SDR tool can use the BladeRF at a time; the modems run alongside it.</span></h2><div id=jobs class=toolgrid></div></div>
 <details class="sect full" id=sect_results open><summary><span class=num>4</span>Results <span class=sub>live table per running tool</span></summary>
   <div id=rfilter class=chips></div><div id=results></div></details>
 <details class="sect full" id=sect_term><summary><span class=num>5</span>Live output <span class=sub>everything the terminal shows</span>
   <span class=right><button onclick="event.preventDefault();ctl('clear',LOGTAB)">clear this</button><button onclick="event.preventDefault();ctl('clear')">clear all</button></span></summary>
   <div id=termbody><div id=logtabs class=jobs style="margin-bottom:8px"></div><pre id=logview class=term></pre>
   <small>Follows the tail unless you scroll up; select text to copy without it jumping.</small></div></details>
 <details class="sect full" id=sect_files><summary><span class=num>6</span>Files <span class=sub>pcaps and recorded sessions</span></summary>
   <div class=two><div><h3 class=sub>pcap files (~/field/pcap) <button style="float:right;font-size:11px" onclick="pcapClear()">clear all</button></h3><div id=pcaps></div>
     <small>click to download to this computer · ✕ deletes it on the mini PC</small></div>
   <div><h3 class=sub>recorded sessions (~/field/records)</h3><div id=records></div>
     <small>each session: stats over time, decoded results and timings, each tool's output, pcaps and the targets' raw IQ - downloads as a zip</small></div></div></details>
</div>
<script>
const TARGETS={},OPTS={},META={};
let lastSig="",LOGTAB="",CUR=null,lastLog="",FILTER="all";
let CELLF='all';
function setCellF(f){CELLF=f;load(CUR)}
function esc(x){return String(x==null?'':x).replace(/"/g,'&quot;')}
function bar(pct,hot){let c=pct>85?"hot":pct>65?"warm":"";return `<div class=bar><i class="${c}" style="width:${Math.max(0,Math.min(100,pct||0))}%"></i></div>`}
function setopt(k,o,v){(OPTS[k]=OPTS[k]||{})[o]=v}
function ctl(action,job,opts){fetch('/api/control',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({action,job,targets:TARGETS[job]||'',opts:opts||OPTS[job]||{},
    spacing:parseFloat(document.getElementById('sp').value)||0.18})}).then(r=>r.json()).then(r=>{if(r&&r.msg&&/need|unknown|could not|no blade/i.test(r.msg))alert(r.msg);poll()})}
function buildJobs(s){if(!s)return;let tools=s.tools||[],order=[],byg={};
  for(const t of tools){META[t.k]=t;if(!(t.group in byg)){byg[t.group]=[];order.push(t.group)}byg[t.group].push(t)}
  let h='';
  for(const g of order){h+=`<div class=toolgroup><div class=gh>${g}</div>`;
    for(const t of byg[g]){let st=s.jobs[t.k]||{},on=st.running;
      // every tool shows its target box and options inline, all the time - nothing hidden behind a gear
      h+=`<div class=jobrow><button class="${on?'on':''}" title="${esc(t.desc||'')}" onclick="ctl('${on?'stop':'start'}','${t.k}')">${on?'■ '+t.label:'▶ '+t.label}</button><div class=jopts>`;
      if(t.target)h+=`<input class=tgtin placeholder="${esc(t.target)}" value="${esc(TARGETS[t.k])}" oninput="TARGETS['${t.k}']=this.value">`;
      for(const o of (t.opts||[])){let ov=(OPTS[t.k]||{})[o.k];
        if(o.type==='check')h+=`<label class=opt><input type=checkbox ${ov?'checked':''} onchange="setopt('${t.k}','${o.k}',this.checked)">${o.label}</label>`;
        else h+=`<input class=optin placeholder="${esc(o.label)}" value="${esc(ov)}" oninput="setopt('${t.k}','${o.k}',this.value)">`}
      h+=`<small id=st_${t.k} class=green></small></div><small>${t.desc||''}${t.sdr?' <span class=grey>· SDR</span>':''}</small></div>`}
    h+=`</div>`}
  document.getElementById('jobs').innerHTML=h||'<small class=grey>loading tools…</small>'}
function renderJobs(s){let tools=s.tools||[];
  let sig=tools.map(t=>t.k+(s.jobs[t.k]&&s.jobs[t.k].running?'1':'0')).join('');
  if(sig!==lastSig){lastSig=sig;buildJobs(s)}
  for(const t of tools){let st=s.jobs[t.k]||{},el=document.getElementById('st_'+t.k);
    if(el)el.textContent=st.running?`running ${st.uptime}s${st.cpu!=null?' · CPU '+st.cpu+'%':''}`:''}}
function dfctl(){let on=CUR&&CUR.jobs&&CUR.jobs.df&&CUR.jobs.df.running;
  ctl(on?'stop':'start','df',{average:parseInt(document.getElementById('dfavg').value)||5,
    bw:document.getElementById('dfbw').value.trim()})}
function dfcell(e,p,op,cid,tech){let sp=parseFloat(document.getElementById('sp').value)||0.18;
  let b=(tech==='GSM'||tech==='NR')?{tech:tech,chan:e,id:p,operator:op,cell_id:cid,spacing:sp}:{earfcn:e,pci:p,operator:op,cell_id:cid,spacing:sp};
  fetch('/api/target',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(r=>r.json()).then(poll)}
// the per-burst feed: newest first, scrollable, last 300 bursts. A grey row marks every stretch of more than
// 0.3 s with nothing from this MAC - with continuous mode under 100 % that is mostly air time not analysed.
let FEEDHOLD=false;
function tsec(t){let p=String(t).split(':');return p.length===3?(+p[0])*3600+(+p[1])*60+parseFloat(p[2]):NaN}
function burstFeed(bs,sm,cellmode){
 let who=cellmode==='gsm'?'this BSIC':cellmode?'this PCI':'this MAC';
 let h=`<h3 class=sub>${cellmode==='gsm'?'Every 2G sync burst from this BSIC (SCH + the FCCH one frame before it, 5 pairs every 235 ms; sync#2 = same BSIC from a second transmitter)':cellmode==='nr'?'Every 5G sync block from this PCI (SS/PBCH, one per beam, burst set every ~20 ms)':cellmode?'Every sync burst from this PCI (PSS every 5 ms, ~71 µs each; sync#2 = same PCI from a second tower)':'Every burst from this MAC'} (newest first)</h3>`;
 if(!bs.length)return h+'<small class=grey>no bursts yet</small>';
 let t0=tsec(bs[bs.length-1].t),t1=tsec(bs[0].t),span=t1-t0,rate=span>0?(bs.length/span).toFixed(1):'-';
 h+=`<div class=row style="margin-bottom:4px"><small>${bs.length} bursts shown over ${span>0?span.toFixed(1):'0'} s (${rate}/s)</small>`+
    `<small class=grey>grey rows = gaps with nothing from ${who}${sm&&sm.analysed_pct<100?' ('+(sm.workers!=null?'continuous mode':'record-then-process')+' analyses '+sm.analysed_pct+'% of air time, so most gaps are skipped air, not silence)':''}${cellmode?' · one '+(cellmode==='nr'?'sync block':cellmode==='gsm'?'546 µs burst':'71 µs burst')+' is weak on its own, so single-burst bearings scatter; the big bearing above averages them':''}</small>`+
    `<a class=dl href="/api/df_bursts" download>download all bursts (df_bursts.csv)</a>`+
    `<label class=opt><input type=checkbox ${FEEDHOLD?'checked':''} onchange="FEEDHOLD=this.checked">pause feed</label></div>`;
 if(cellmode)h+=syncGroups(bs);
 let rows='';
 for(let i=0;i<bs.length;i++){let r=bs[i];
   if(i>0){let g=tsec(bs[i-1].t)-tsec(r.t);if(g>(cellmode==='gsm'?0.06:cellmode==='nr'?0.03:cellmode?0.05:0.3))rows+=`<tr><td colspan=9 class=grey style="text-align:center;font-size:11px">··· ${g.toFixed(2)} s with nothing from ${who} ···</td></tr>`}
   rows+=`<tr><td>${r.t}<td>${r.kind}<td>${r.frame}<td>${r.mbps}<td>${r.dur_us}<td>${cell(r.snr)}<td>${r.bearing!==''?r.bearing+'°':'-'}<td>${cell(r.coh)}<td>${r.delay_ms}</tr>`}
 return h+`<div id=feedbox class=tbox style="max-height:420px"><table><thead><tr><th>on air (UTC)<th>type<th>frame<th>Mbps<th>length µs<th>SNR<th>bearing<th>coh<th>delay ms</tr></thead><tbody>${rows}</tbody></table></div>`}
function dfzero(a){if(a==='zero'&&!confirm('Is the front of the car pointing straight at this target right now? The last ~10 s of bursts will be taken as 0°.'))return;
 fetch('/api/df_zero',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({action:a})}).then(r=>r.json()).then(r=>{if(r&&r.msg)alert(r.msg);poll()})}
function med(a){if(!a.length)return null;a=a.slice().sort((x,y)=>x-y);let m=a.length>>1;return a.length%2?a[m]:(a[m-1]+a[m])/2}
// The two sync bursts of each 10 ms frame can come from different tower antennas: show one bearing per group
// (strong / weak) instead of only the blend, and highlight the stronger one.
function groupNote(bs){let g={};
 for(const r of bs){if(r.bearing===''||!/strong|weak|beam|SCH|FCCH/.test(r.frame||''))continue;(g[r.frame]=g[r.frame]||[]).push(parseFloat(r.bearing))}
 let ks=Object.keys(g);if(ks.length<2)return '';
 let m=ks.map(k=>[k,med(g[k])]),lo=Math.min(...m.map(x=>x[1])),hi=Math.max(...m.map(x=>x[1]));
 return `<div style="margin-top:8px;font-size:12.5px">per group: ${m.map(x=>`${x[0]} <b>${x[1]>=0?'+':''}${x[1].toFixed(1)}°</b>`).join(' · ')}`+
  (hi-lo>10?` <span class=yellow>- they disagree by ${(hi-lo).toFixed(0)}°, so the big number (their average) is not trustworthy: check the antenna spacing/placement, or it is a reflection</span>`:` <span class=green>- they agree</span>`)+`</div>`}
function syncGroups(bs){let g={};
 for(const r of bs){let k=String(r.frame||'sync');(g[k]=g[k]||{snr:[],br:[]});
   if(r.snr!=='')g[k].snr.push(parseFloat(r.snr));if(r.bearing!=='')g[k].br.push(parseFloat(r.bearing))}
 let ks=Object.keys(g).filter(k=>/strong|weak|beam|SCH|FCCH/.test(k));if(!ks.length)return '';
 let beams=ks.some(k=>/beam/.test(k)),gsm=ks.some(k=>/SCH|FCCH/.test(k));
 ks.sort((a,b)=>(med(g[b].snr)||0)-(med(g[a].snr)||0));
 let mx=med(g[ks[0]].snr),rows=ks.map(k=>{let s=med(g[k].snr),b=med(g[k].br),top=k===ks[0];
   return `<tr${top?' style="color:#3fb950;font-weight:600"':''}><td>${k}${top?(beams?' ★ strongest':gsm?' ★ strongest':' ★ stronger'):''}<td>${g[k].br.length}<td>${s==null?'-':s.toFixed(1)}<td>${b==null?'-':b.toFixed(1)+'°'}</tr>`}).join('');
 let spread='';if(ks.length>=2){let b0=med(g[ks[0]].br),b1=med(g[ks[1]].br);if(b0!=null&&b1!=null)spread=Math.abs(b0-b1).toFixed(0)}
 return `<div style="margin:4px 0 8px"><small class=grey>${gsm?`The BTS sends a frequency-correction burst (FCCH) then a sync burst (SCH) one frame later, from the same antenna - their bearings should agree. ${ks.some(k=>/#2/.test(k))?'<b class=red>sync#2 = the same BSIC at a different frame timing: a second transmitter claiming to be this cell (possible fake BTS)</b>':''}`:beams?`This gNB sends its sync block on ${ks.length} beam${ks.length>1?'s':''}, one after another. Each beam's own bearing (median over the blocks below) - they all come from the same mast, so they should agree; a beam that disagrees is mostly a reflection. The strongest beam is the one pointing at you.`:`This tower's bursts alternate every 5 ms between two groups (likely two of its antennas). Each group's own bearing (median over the bursts below)${spread?' - they differ by '+spread+'°':''}. The stronger one is usually the more direct path, but check it against the real tower position when testing.`}</small>`+
   `<table style="max-width:520px"><thead><tr><th>group<th>bursts<th>SNR<th>bearing</tr></thead><tbody>${rows}</tbody></table></div>`}
function dfwifi(ch,band,mac,ssid,std){if(!mac||!ch){alert('give the Wi-Fi MAC and its channel');return}
  band=String(band||'');band=band.startsWith('2')?'2.4':band.startsWith('6')?'6':band?'5':(parseInt(ch)<=14?'2.4':'5');
  fetch('/api/wifi_target',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({mac:mac,channel:ch,band:band,ssid:ssid||'',std:std||'',stream:document.getElementById('wfstream').checked,workers:parseInt(document.getElementById('wfworkers').value)||4,average:parseInt(document.getElementById('dfavg').value)||5,
    spacing:parseFloat(document.getElementById('sp').value)||0.18})}).then(r=>r.json()).then(r=>{if(r&&r.msg&&/need|could not|no blade/i.test(r.msg))alert(r.msg);poll()})}
function wfbtn(ch,band,mac,ssid,std){if(!mac||!ch||!/^[0-9a-f]{2}(:[0-9a-f]{2}){5}$/i.test(mac))return '';
  return `<button class=df onclick="dfwifi('${esc(ch)}','${esc(band)}','${esc(mac)}','${esc(String(ssid||'').replace(/'/g,''))}','${esc(std||'')}')">DF</button>`}
function pcapDel(n){if(confirm('Delete '+n+'?'))fetch('/api/pcap_delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n})}).then(r=>r.json()).then(poll)}
function recDel(n){if(confirm('Delete capture '+n+' (the whole folder)?'))fetch('/api/record_delete',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name:n})}).then(r=>r.json()).then(poll)}
function pcapClear(){if(confirm('Delete ALL pcap files in ~/field/pcap? (files already saved inside a capture folder are kept)'))fetch('/api/pcap_clear',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).then(r=>r.json()).then(poll)}
function rec(){let lb=(document.getElementById('reclabel')||{}).value||'';
 fetch('/api/record',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({label:lb})}).then(r=>r.json()).then(poll)}
function compass(deg,col){ // half dial: -90 (left) .. 0 (ahead) .. +90 (right)
 let W=240,H=138,cx=120,cy=124,r=104,t='';
 for(let a=-90;a<=90;a+=10){let q=a*Math.PI/180,l=a%30?7:14,x1=cx+r*Math.sin(q),y1=cy-r*Math.cos(q),x2=cx+(r-l)*Math.sin(q),y2=cy-(r-l)*Math.cos(q);
   t+=`<line x1=${x1.toFixed(1)} y1=${y1.toFixed(1)} x2=${x2.toFixed(1)} y2=${y2.toFixed(1)} stroke="#3a4654" stroke-width=${a%30?1:2} />`;
   if(a%30===0)t+=`<text x=${(cx+(r-26)*Math.sin(q)).toFixed(1)} y=${(cy-(r-26)*Math.cos(q)+4).toFixed(1)} fill="#6e7c8a" font-size=11 text-anchor=middle>${a>0?'+':''}${a}</text>`}
 let n='';if(deg!=null){let q=Math.max(-90,Math.min(90,deg))*Math.PI/180;
   n=`<line x1=${cx} y1=${cy} x2=${(cx+(r-4)*Math.sin(q)).toFixed(1)} y2=${(cy-(r-4)*Math.cos(q)).toFixed(1)} stroke="${col}" stroke-width=4 stroke-linecap=round />`}
 return `<svg viewBox="0 0 ${W} ${H}" width=${W} height=${H}><path d="M${cx-r} ${cy} A${r} ${r} 0 0 1 ${cx+r} ${cy}" fill="none" stroke="#26313d" stroke-width=2 />${t}${n}<circle cx=${cx} cy=${cy} r=6 fill="${col}" /><text x=${cx} y=12 fill="#8b98a5" font-size=10 text-anchor=middle>ahead</text></svg>`}
function renderHeader(s){let j=s.jobs||{},hw=s.hw||{},sy=s.sys||{},p=[];
 let run=Object.keys(j).filter(k=>j[k].running).map(k=>k==='df'?'Direction find':(META[k]?META[k].label:k));
 p.push(`<span class="pill2 ${hw.blade?(sy.blade_busy?'busy':'on'):''}" title="BladeRF SDR"><i></i>SDR ${hw.blade?(sy.blade_busy?'in use':'ready'):'not found'}</span>`);
 p.push(`<span class="pill2 ${hw.modems?'on':''}" title="Calyx modems (2G/4G)"><i></i>2G/4G modems ${hw.modems!=null?hw.modems:'?'}</span>`);
 p.push(`<span class="pill2 ${hw.quectel?'on':''}" title="Quectel 5G modem"><i></i>5G modem ${hw.quectel?'ready':'not found'}</span>`);
 let cp=sy.cpu;p.push(`<span class="pill2 ${cp==null?'':cp>85?'busy':'on'}"><i></i>CPU ${cp!=null?cp+'%':'-'}${sy.temp!=null?' · '+sy.temp+'°C':''}</span>`);
 p.push(`<span class=pill2 style="color:var(--text)">${run.length?'running: <b>'+run.join(', ')+'</b>':'<span class=grey>nothing running</span>'}</span>`);
 document.getElementById('hdrstat').innerHTML=p.join('')}
function dial(deg){let w=31,i=Math.max(0,Math.min(w-1,Math.round((deg+90)/180*(w-1))));return '['+'-'.repeat(i)+'|'+'-'.repeat(w-1-i)+']'}
function st(l,v){return `<div class=stat><span>${l}</span><span>${v}</span></div>`}
const RCATS=[['all','All'],['ok','Decoded'],['part','Partial'],['none','Nothing'],['empty','Empty']];
const RUNIT={lte:'freq',nr:'freq',gsm:'ARFCN',wifi:'channel',lte_track:'cell',gsm_track:'cell',nr_track:'cell',
 wifi_watch:'device',compare:'cell',compare_gsm:'cell',compare_both:'cell',sync:'cell',modem_timing:'band'};
const RORDER=['lte','lte_track','lte_track_log','nr','nr_track','nr_track_log','gsm','gsm_track','gsm_track_log','wifi','wifi_watch','wifi_watch_log','compare','compare_gsm','compare_both','sync','modem_timing'];
function setFilter(f){FILTER=f;renderResults(CUR)}
function cell(v){return (v===''||v==null)?'<span class=grey>-</span>':v}
function attTable(k,tb,run){let ri=tb.cols.indexOf('Result'),unit=RUNIT[k]||'row';
 if(tb.log)return logTable(k,tb,run);
 let mi=k==='wifi_watch'?tb.cols.indexOf('MAC'):-1,ci=tb.cols.indexOf('Ch'),dfc=mi>=0;
 const rowch=r=>{let c=String(ci>=0?r.vals[ci]:tb.wifi_ch||'').match(/\\d+/);return c?c[0]:''};
 let rows=tb.rows.filter(r=>FILTER==='all'||r.cat===FILTER),h='';
 h+=`<div class=rtab><div class=rh><b>${tb.label}</b><small class=grey>${rows.length} of ${tb.rows.length} ${unit}${run?' · running':' · stopped'}</small></div>`;
 if(!rows.length)h+=`<small class=grey>nothing matches this filter yet</small>`;
 else h+=`<div class=tbox><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+(dfc?'<th>':'')+`</tr></thead><tbody>`+
   rows.map(r=>`<tr>`+r.vals.map((v,i)=>i===ri?`<td><span class="pill ${r.cat}">${cell(v)}</span>`:`<td>${cell(v)}`).join('')+
     (dfc?`<td>${wfbtn(rowch(r),(tb.wifi_band==='6'?'6':''),r.vals[mi],'')}`:'')+`</tr>`).join('')+`</tbody></table></div>`;
 return h+`</div>`}
function logTable(k,tb,run){
 let h=`<div class=rtab><div class=rh><b>${tb.label}</b><small class=grey>${tb.rows.length}${tb.total>tb.rows.length?' newest of '+tb.total:''} rows${run?' · running':' · stopped'}</small></div>`;
 return h+`<div class=tbox style="max-height:300px"><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+`</tr></thead><tbody>`+
   tb.rows.map(r=>`<tr class="lg ${r.cat}">`+r.vals.map(v=>`<td>${cell(v)}`).join('')+`</tr>`).join('')+`</tbody></table></div></div>`}
function renderResults(s){if(!s)return;let at=s.attempts||{},rs=s.results||{},rh='';
 document.getElementById('rfilter').innerHTML = Object.keys(at).length
   ? RCATS.map(c=>`<span class="chip${FILTER===c[0]?' on':''}" onclick="setFilter('${c[0]}')">${c[1]}</span>`).join('') : '';
 // per-frequency attempts table for each running SDR scan/track/compare, known keys first then any others.
 // Wi-Fi's per-channel sweep table is only shown when it has channel rows (otherwise it just duplicates
 // the "access points" table below with an empty block), so skip it when empty.
 const skipAtt=(k,tb)=>k==='wifi'&&!(tb.rows&&tb.rows.length);
 let shown={};
 const jr=k=>{let j=s.jobs[k.replace(/_log$/,'')];return j&&j.running};
 for(const k of RORDER)if(at[k]){if(!skipAtt(k,at[k]))rh+=attTable(k,at[k],jr(k));shown[k]=1}
 for(const k in at)if(!shown[k]&&!skipAtt(k,at[k]))rh+=attTable(k,at[k],jr(k));
 // the modems' own cell tables (2G CALYX, 5G Quectel): one row per cell, strongest first
 for(const [k,who] of [['modem','CALYX 4G'],['modem2g','CALYX 2G'],['modem5g','Quectel']]){if(!rs[k])continue;
   let tb=rs[k],run=s.jobs[k]&&s.jobs[k].running,ti=tb.cols.indexOf('Tech'),ri=tb.cols.findIndex(c=>c==='RSRP'||c==='RSSI');
   let rows=(tb.rows||[]).slice().sort((a,b)=>(ti>=0?((a[ti]==='NR'?0:1)-(b[ti]==='NR'?0:1)):0)||(+b[ri]||-999)-(+a[ri]||-999));
   if(!rows.length&&!run)continue;
   let n5=ti>=0?rows.filter(r=>r[ti]==='NR').length:0;
   let cnt=k==='modem5g'?`${n5} 5G${rows.length>n5?', '+(rows.length-n5)+' 4G':''}`:`${rows.length} ${k==='modem'?'4G':'2G'} cell(s)`;
   rh+=`<div class=rtab><div class=rh><b>${tb.label} — cells (${who})</b><small class=grey>${cnt}${run?' · running':' · stopped'}</small></div>`;
   if(!rows.length)rh+=`<small class=grey>${tb.note||(k==='modem5g'?'no cells yet - a sweep takes about 30 s to 2 min':(k==='modem'?'no 4G cells yet - a scan takes about 30-60 s':'no 2G cells yet'))}</small></div>`;
   else rh+=`<div class=tbox><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+`</tr></thead><tbody>`+
     rows.map(r=>`<tr>`+r.map((v,i)=>i===ti?`<td>${v==='NR'?'<b>5G</b>':'4G'}`:`<td>${cell(v)}`).join('')+`</tr>`).join('')+`</tbody></table></div></div>`}
 // Wi-Fi keeps its per-access-point list too (the attempts table is per channel, not per AP)
 for(const k in rs){if(k!=='wifi')continue;let tb=rs[k],run=s.jobs[k]&&s.jobs[k].running;
   rh+=`<div class=rtab><div class=rh><b>${tb.label} — access points</b><small class=grey>${tb.rows.length} AP(s)${run?' · running':' · stopped'}</small></div>`;
   if(!tb.rows||!tb.rows.length){rh+=`<small class=grey>${tb.note||'no APs yet'}</small></div>`;continue}
   let bi=tb.cols.indexOf('BSSID'),ci=tb.cols.indexOf('Ch'),gi=tb.cols.indexOf('Band'),ni=tb.cols.indexOf('SSID'),di=tb.cols.indexOf('Std');
   rh+=`<div class=tbox><table><thead><tr>`+tb.cols.map(c=>`<th>${c}`).join('')+`<th></tr></thead><tbody>`+
     tb.rows.map(r=>`<tr>`+r.map(v=>`<td>${cell(v)}`).join('')+`<td>${wfbtn(r[ci],r[gi],r[bi],r[ni],di>=0?r[di]:'')}</tr>`).join('')+`</tbody></table></div></div>`}
 document.getElementById('results').innerHTML=rh||'<small class=grey>start a scan (LTE 4G / 5G NR / GSM 2G / Wi-Fi) to see its results table here</small>';}
function renderLatency(s){let el=document.getElementById('latency');if(!el)return;
 let at=(s&&s.attempts)||{},d=s&&s.timings&&s.timings.df,rows=[];
 for(const k of RORDER){let tb=at[k];if(!tb)continue;
   let run=s.jobs[k]&&s.jobs[k].running;
   let di=tb.cols.findIndex(c=>/decode ms/i.test(c));if(di<0)continue;
   let si=tb.cols.findIndex(c=>/dBFS|strength|power|RSRP|level/i.test(c)),dms='',sig='';
   for(let i=tb.rows.length-1;i>=0;i--){let v=tb.rows[i].vals[di];if(v!==''&&v!=null){dms=v;if(si>=0)sig=tb.rows[i].vals[si];break}}
   if(dms===''&&!run)continue;
   rows.push({label:tb.label,run:run,dms:dms,sig:sig,sigcol:si>=0?tb.cols[si]:''})}
 let h='';
 let sm=s&&s.df&&s.df.stream;
 if(sm)h+=`<div class=stat><span><b>Direction find (continuous)</b> <small class=grey>${sm.block_ms} ms block decoded in ${sm.decode_ms} ms x ${sm.workers} workers · analysed ${sm.analysed_pct}% of air time · behind ${sm.behind_ms} ms</small></span><span>burst on air → bearing <b>${sm.delay_ms} ms</b></span></div>`;
 if(d&&d.total_last!=null)h+=`<div class=stat><span><b>Direction find</b> <small class=grey>capture ${d.capture_last} ms + process ${d.bearing_last} ms</small></span><span><b>${d.total_last} ms</b>/reading · raw IQ ${d.held_mb} MB <small class=grey>@ ${d.msps} Msps</small></span></div>`;
 for(const r of rows)h+=`<div class=stat><span>${r.label} ${r.run?'<span class=green>· running</span>':'<span class=grey>· stopped</span>'}</span><span>${r.dms!==''?'decode <b>'+r.dms+' ms</b>':'<span class=grey>—</span>'}${(r.sig!==''&&r.sig!=null)?' · '+r.sig+' <small class=grey>'+r.sigcol+'</small>':''}</span></div>`;
 el.innerHTML=h||'<small class=grey>start a scan or Direction find to see live capture / process / decode latency here</small>'}
function renderTimings(t){t=t||{};let d=t.df,s=t.stability,dec=t.decode||{},cards='';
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
 if(s){cards+=`<div class=tcard><h3>Stability (${s.kind})</h3>`+
   st('up',`${s.up_s} s`)+
   st('readings',`${s.readings} (${s.rate}/s)`)+
   st('acquired / not-seen',`${s.acquired}× / ${s.notseen}×`)+
   st('clone flags',`${s.clone}×`)+
   st('median confidence',`${s.conf}`)+
   st('median jitter',`±${s.jitter}°`)+`</div>`}
 document.getElementById('dftim').innerHTML=cards||'<small class=grey>start Direction find to see per-reading timing, IQ held and stability here</small>'}
function load(s){if(!s||!s.sys){return}
 CUR=s;
 document.getElementById('clock').textContent=s.time;
 document.getElementById('dfmode').textContent=s.df_mode==='auto'?'auto (modem pick)':s.df_mode;
 renderHeader(s);
 let dfon=s.jobs.df&&s.jobs.df.running,dfb=document.getElementById('dfbtn');
 dfb.textContent=dfon?'■ stop Direction find':'▶ start Direction find';dfb.className='primary'+(dfon?' on':'');
 document.getElementById('dfstat').textContent=dfon?`running ${s.jobs.df.uptime}s`:'stopped';
 document.getElementById('recbtn').textContent=s.recording?'■ stop recording':'● record';
 document.getElementById('recbtn').className=s.recording?'on':'';
 document.getElementById('recstat').innerHTML=s.recording?` <span class=green>REC</span> ${s.rec_label||''} · ${s.rec_rows||0} snapshots · ${s.rec_pcaps||0} pcap(s)${s.rec_iq?' · '+s.rec_iq+' IQ':''}`:'';
 {let rl=document.getElementById('reclabel');if(rl&&s.recording&&rl.value!==s.rec_label)rl.value=s.rec_label;}
 renderJobs(s);
 let sy=s.sys,h='';
 h+=`<div class=stat><span>CPU <small class=grey>all ${sy.cores||'?'} cores, like top</small></span><span>${sy.cpu_total!=null?sy.cpu_total+'%':'-'}</span></div>`+bar(sy.cpu);
 h+=`<div class=stat><span>&nbsp;&nbsp;<small class=grey>whole PC (of 100%)</small></span><span>${sy.cpu!=null?sy.cpu+'%':'-'}</span></div>`;
 if(sy.blade_busy)h+=`<div class=stat><span>&nbsp;&nbsp;of which SDR/blade</span><span>${sy.sdr_cpu!=null?sy.sdr_cpu+'%':'-'}</span></div>`+bar(sy.sdr_cpu!=null?sy.sdr_cpu/(sy.cores||1):null);
 let mp=sy.mem_total?100*sy.mem_used/sy.mem_total:0;
 h+=`<div class=stat><span>Memory</span><span>${sy.mem_used||'-'} / ${sy.mem_total||'-'} MB</span></div>`+bar(mp);
 h+=`<div class=stat><span>Load (1m)</span><span>${sy.load!=null?sy.load:'-'}</span></div>`;
 h+=`<div class=stat><span>CPU temp</span><span>${sy.temp!=null?sy.temp+' °C':'-'}</span></div>`;
 h+=`<div class=stat><span>Disk free</span><span>${sy.disk_free_gb!=null?sy.disk_free_gb+' GB':'-'}</span></div>`;
 document.getElementById('sys').innerHTML=h;
 let d=s.df,dh='';
 if(d&&d.target){let t=d.target,b=d.bearing;
   dh=t.wifi?`<div class=row><span class="tech tw">Wi-Fi</span><b class=dftarget>${t.mac}</b> ${t.ssid||''} channel ${t.channel} (${t.band} GHz) <small class=grey>MAC-gated: only this device's frames${t.ofdm_only?' · OFDM only (this AP has 802.11b off: 20 Msps, faster)':''}</small></div>`+
       ''
     :t.freq?`<div class=row>${t.tech==='GSM'?'<span class="tech t2">2G</span>':'<span class="tech t5">5G</span>'}<b class=dftarget>${t.tech==='GSM'?'ARFCN '+t.chan+' · BSIC '+t.id:'NR-ARFCN '+t.chan+' · PCI '+t.id}</b> ${t.operator||''} ${t.cell_id!=null?'Cell ID '+t.cell_id:''} ${t.gated?(t.tech==='GSM'?'<small class=grey>BSIC-gated: only this BTS (its SCH sync bursts, BSIC decoded and checked, plus the FCCH before each)</small>':'<small class=grey>PCI-gated: only sync blocks from this gNB (PSS+SSS+PBCH), every beam</small>'):`<small class=yellow>frequency-only: strongest signal on this channel${t.tech==='GSM'?' (200 kHz)':''}, not gated to this ${t.tech==='GSM'?'BSIC':'PCI'} yet</small>`}</div>`
     :`<div class=row><span class="tech t4">4G</span><b class=dftarget>EARFCN ${t.earfcn} · PCI ${t.pci}</b> ${t.operator||''} ${t.cell_id!=null?'Cell ID '+t.cell_id:''}</div>`;
   if(t.spacing_ok===false)dh+=`<div class=warnbox><b>Antennas too far apart for this frequency.</b> ${t.mhz?t.mhz+' MHz needs':'This needs'} spacing under <b>${t.half_wave_mm} mm</b>, but spacing is set to ${Math.round((parseFloat(document.getElementById('sp').value)||0)*1000)} mm - the bearing will jump about and can point the wrong way. Move the antennas closer and type the real spacing in the top bar.</div>`;
   {let col=b?(b.conf>0.6?'green':b.conf>0.3?'yellow':'grey'):'grey',cc=b?(b.conf>0.6?'var(--ok)':b.conf>0.3?'var(--warn)':'var(--mute)'):'var(--mute)';
     dh+=`<div class=hero><div>${compass(b?b.bearing:null,cc)}</div><div>`+
       (b?`<div class=row style="align-items:baseline"><span class="big ${col}">${b.bearing>=0?'+':''}${b.bearing.toFixed(1)}°</span><span class=grey>${b.bearing>3?'to the right':b.bearing<-3?'to the left':'straight ahead'}</span></div>`+
          `<div class=row style="margin-top:8px"><span>confidence</span><span class=meter><i style="width:${Math.round(100*Math.max(0,Math.min(1,b.conf)))}%;background:${cc}"></i></span><b class="${col}">${b.conf.toFixed(2)}</b><small class=grey>${b.conf>0.6?'good':b.conf>0.3?'fair':'weak - keep still or move closer'}</small></div>`
         :`<div class="big grey">—</div><div class=grey style="margin-top:6px">${dfon?'waiting for the first bearing…':'press <b>▶ start Direction find</b>'}</div>`)+
       groupNote(d.bursts||[])+`<div class=grey style="margin-top:8px;font-size:12px">0° = straight ahead of the antenna pair, + right, − left. A two-antenna pair cannot tell front from back.</div></div></div>`}
   if(b&&b.clone)dh+=`<div class=red><b>PCI seen from more than one direction - possible clone / fake cell</b></div>`;
   {let c=d.cal;dh+=`<div class=row style="margin-top:4px"><small>zero offset ${c&&c.cal_phase!=null?`<b>${c.cal_phase>=0?'+':''}${c.cal_phase.toFixed(3)} rad</b> <span class=grey>set ${String(c.utc||'').slice(11,16)} UTC from ${c.bursts} bursts (read ${c.was_deg}° before)</span>`:'<span class=yellow>not set for this frequency</span>'}</small>`+
     `<button onclick="dfzero('zero')" title="Point the front of the car straight at this target, let DF run ~10 s, then press">zero here (pointing straight at it)</button>`+
     (c&&c.cal_phase!=null?`<button onclick="dfzero('clear')">clear offset</button>`:'')+`</div>`}
   if(t.wifi||(t.freq&&d.stream)){let sm=d.stream,bs=d.bursts||[];
     if(sm)dh+=`<div class=kpis>`+
       `<div class=kpi><span>air time analysed</span><b class="${sm.analysed_pct>=90?'green':sm.analysed_pct>=40?'yellow':'red'}">${sm.analysed_pct}%</b></div>`+
       `<div class=kpi><span>burst on air → bearing</span><b>${sm.delay_ms} ms</b></div>`+
       `<div class=kpi><span>behind the radio</span><b>${sm.behind_ms} ms</b></div>`+
       `<div class=kpi><span>continuous stream</span><b>${sm.msps} Msps ×2</b></div>`+
       `<div class=kpi><span>block ${sm.block_ms} ms decoded in</span><b>${sm.decode_ms} ms${sm.workers!=null?' ×'+sm.workers:''}</b></div>`+
       `<div class=kpi><span>gaps · skipped</span><b>${sm.gaps} · ${sm.skipped_s} s</b></div></div>`;
     else if(t.stream)dh+=`<div class=grey style="margin-top:6px">continuous mode: stream figures appear here once it runs (if the stream cannot start it falls back to record-decode-repeat - see Live output)</div>`;
     dh+=burstFeed(bs,sm,t.freq?(t.tech==='GSM'?'gsm':'nr'):(t.wifi?undefined:true))}
   else if(d.bursts&&d.bursts.length){let tdf=s.timings&&s.timings.df;
     dh+=burstFeed(d.bursts,tdf&&tdf.total_last?{analysed_pct:Math.min(100,Math.round(100*tdf.chunk_ms/tdf.total_last))}:null,t.freq?(t.tech==='GSM'?'gsm':'nr'):true)}
   if(!b&&dfon&&t.wifi)dh+=`<div class=grey>waiting for frames from this MAC - is it on this channel and active?</div>`}
 else dh=`<div class=empty>No target yet.<br>Start a <b>Modem scan</b> (Tools) and press <b>DF</b> on a cell in Targets, or pick a Wi-Fi device below.</div>`;
 {let fb=document.getElementById('feedbox'),st=fb?fb.scrollTop:0;
  if(!(FEEDHOLD&&fb))document.getElementById('df').innerHTML=dh;
  fb=document.getElementById('feedbox');if(fb&&st)fb.scrollTop=st;}
 renderTimings(s.timings);
 let c='';const TN={GSM:'2G',LTE:'4G',NR:'5G'},TC={GSM:'t2',LTE:'t4',NR:'t5'};
 let wr=[],wt=(s.results||{}).wifi;
 if(wt&&wt.rows){let bi=wt.cols.indexOf('BSSID'),ci=wt.cols.indexOf('Ch'),gi=wt.cols.indexOf('Band'),ni=wt.cols.indexOf('SSID'),di=wt.cols.indexOf('Std'),
   si=wt.cols.findIndex(x=>/dBm|RSSI|signal|power|level/i.test(x));
   wr=wt.rows.map(r=>({ch:r[ci],band:r[gi],mac:r[bi],ssid:r[ni],std:di>=0?r[di]:'',sig:si>=0?r[si]:''}))}
 let cnt={all:s.cells.length+wr.length,GSM:0,LTE:0,NR:0,WIFI:wr.length};for(const r of s.cells)cnt[r.tech||'LTE']=(cnt[r.tech||'LTE']||0)+1;
 document.getElementById('cellf').innerHTML=[['all','All'],['GSM','2G'],['LTE','4G'],['NR','5G'],['WIFI','Wi-Fi']].map(x=>`<span class="chip${CELLF===x[0]?' on':''}" onclick="setCellF('${x[0]}')">${x[1]} <small>${cnt[x[0]]||0}</small></span>`).join('');
 for(const r of s.cells){if(CELLF!=='all'&&CELLF!==(r.tech||'LTE'))continue;let T=s.df&&s.df.target,tech=r.tech||'LTE';
   let t=T&&(T.freq?(T.tech===tech&&T.chan==r.chan&&T.id==r.id):(tech==='LTE'&&T.earfcn==r.chan&&T.pci==r.id));
   let cid=r.cell_id!=null&&r.cell_id!==''?r.cell_id:null;
   c+=`<tr class="${t?'tgt':''}"><td><span class="tech ${TC[tech]||''}">${TN[tech]||tech}</span>${r.band?' <small class=grey>'+(/^\\d/.test(r.band)?'n':'')+r.band+'</small>':''}<td>${r.chan}<td>${r.id}<td>${r.operator||''}<td>${cid!=null?cid:'-'}<td>${r.rsrp!=null?r.rsrp:'-'}<td>${r.rsrq||'-'}<td>${r.modem_seen||'-'}`+
      `<td class="${r.decoded?'green':'grey'}">${tech!=='LTE'?'':r.decoded?'decoded':'-'}<td>${r.sdr_seen||'-'}`+
      `<td><button class=df title="${tech==='GSM'?'one-tower DF (BSIC-gated)':'one-tower DF (PCI-gated)'}" onclick="dfcell(${r.chan},${r.id},'${(r.operator||'').replace(/'/g,'')}',${cid!=null?JSON.stringify(String(cid)).replace(/"/g,"'"):'null'},'${tech}')">DF</button></tr>`}
 if(CELLF==='all'||CELLF==='WIFI')for(const w of wr){let T=s.df&&s.df.target,t=T&&T.wifi&&String(T.mac).toLowerCase()===String(w.mac).toLowerCase();
   c+=`<tr class="${t?'tgt':''}"><td><span class="tech tw">Wi-Fi</span> <small class=grey>${w.band||''}</small><td>${cell(w.ch)}<td>-<td>${cell(w.ssid)}<td>${cell(w.mac)}<td>${cell(w.sig)}<td>-<td>-<td class=green>decoded<td>-<td>${wfbtn(w.ch,w.band,w.mac,w.ssid,w.std)}</tr>`}
 document.getElementById('cells').innerHTML=c||`<tr><td colspan=11 class=grey>${CELLF==='all'?'no cells yet - start a modem scan (2G, 4G or 5G) or a Wi-Fi scan':'nothing in this filter yet'}</td></tr>`;
 // when there is nothing live to point at, collapse this card to a single line instead of a big empty/stale table
 let slim=!s.cells.length&&!wr.length&&!s.modem_on;
 document.getElementById('cellbody').style.display=slim?'none':'';
 let note=document.getElementById('cellnote');
 if(note)note.innerHTML=s.modem_on?`<span class=green>modem running</span> · updated ${s.cells_age!=null?s.cells_age+'s ago':'-'} · click DF on a cell to point the blade at it`
   :slim?`<div class=empty>Start <b>Modem scan</b> (or Modem 2G / 5G scan, or Wi-Fi APs) in Tools to see what is around you, then press <b>DF</b> on one.</div>`
   :`<span class=yellow>modem not running</span> - these cells are the last scan${s.cells_age!=null?' ('+s.cells_age+'s ago)':''}; start Modem scan for live cells`;
 renderResults(s);
 renderLatency(s);
 let logs=s.logs||{},tabs=Object.keys(logs);
 if(!tabs.includes(LOGTAB))LOGTAB=tabs[0]||'';
 document.getElementById('logtabs').innerHTML=tabs.map(t=>`<button class="${t===LOGTAB?'on':''}" onclick="LOGTAB='${t}';lastLog='';poll()">${META[t]?META[t].label:t}</button>`).join('')||'<small class=grey>start a tool to see its full live output here</small>';
 let lv=document.getElementById('logview');
 if(!document.getElementById('sect_term').open){
   // terminal collapsed - skip the expensive textContent rewrite entirely
 }else{
 let txt=(logs[LOGTAB]||[]).join('\\n')||'(no output yet)';
 // Only touch the terminal when the text actually changed AND the user is not mid-selection in it. Rewriting
 // textContent every second wiped any highlight (so copy failed) and fought with scrolling; this leaves it alone
 // while you read, select or scroll up, and only follows the tail when you are already at the bottom.
 let sel=window.getSelection();
 let selecting=sel&&!sel.isCollapsed&&lv.contains(sel.anchorNode);
 if(txt!==lastLog&&!selecting){
   let atEnd=lv.scrollTop+lv.clientHeight>=lv.scrollHeight-40;
   lv.textContent=txt;lastLog=txt;
   if(atEnd)lv.scrollTop=lv.scrollHeight;                     // follow the tail unless the user scrolled up
 }
 }
 let pc=s.pcaps||[];
 document.getElementById('pcaps').innerHTML=pc.length?pc.map(f=>`<div class=stat><span><a class=dl href="/api/pcap?name=${encodeURIComponent(f.name)}" download>${f.name}</a></span><span>${f.mb} MB · ${f.age}s ago <span class=del title="delete" onclick="pcapDel('${f.name}')">✕</span></span></div>`).join(''):'<small class=grey>none yet</small>';
 let rc=s.records||[],re=document.getElementById('records');
 if(re)re.innerHTML=rc.length?rc.map(f=>`<div class=stat><span><a class=dl href="/api/record_zip?dir=${encodeURIComponent(f.name)}" download>${f.name}.zip</a></span><span>${f.mb} MB · ${f.files} file(s)${f.pcaps?', '+f.pcaps+' pcap':''}${f.iq?', '+f.iq+' IQ':''}${f.terminals?', '+f.terminals+' terminal':''} · ${f.age}s ago <span class=del title="delete" onclick="recDel('${f.name}')">✕</span></span></div>`).join(''):'<small class=grey>none yet - type a label and hit ● record</small>';
}
function poll(){fetch('/api/state').then(r=>r.json()).then(load).catch(()=>{})}
// remember which sections are open/closed (per browser)
for(const d of document.querySelectorAll('details[id]')){
 try{let v=localStorage.getItem('open_'+d.id);if(v!==null)d.open=v==='1'}catch(e){}
 d.addEventListener('toggle',()=>{try{localStorage.setItem('open_'+d.id,d.open?'1':'0')}catch(e){}if(d.id==='sect_term'&&d.open){lastLog='';load(CUR)}})}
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
        from urllib.parse import urlparse, parse_qs
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            return self._static("index.html")
        if u.path.startswith("/static/"):
            return self._static(u.path[len("/static/"):])
        if u.path in ("/classic", "/classic/"):
            return self._send(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/v2/live":
            return self._send(200, json.dumps(W.live(self.sup), default=str))
        if u.path.startswith("/api/v2/part/"):
            return self._send(200, json.dumps(W.part(self.sup, u.path[len("/api/v2/part/"):], parse_qs(u.query)),
                                              default=str))
        if u.path == "/api/v2/file":
            q = parse_qs(u.query)
            return self._serve_file(W.file_path((q.get("kind") or [""])[0], (q.get("name") or [""])[0]))
        if self.path.startswith("/api/state"):
            return self._send(200, json.dumps(build_state(self.sup)))
        if self.path.startswith("/api/pcap?"):
            return self._serve_pcap()
        if self.path.startswith("/api/record_zip?"):
            return self._serve_record_zip()
        if self.path.startswith("/api/df_bursts"):
            p = os.path.join(self.sup.field, "df_bursts.csv")
            try:
                with open(p, "rb") as fh:
                    data = fh.read()
            except OSError:
                return self._send(404, "{}")
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Disposition", "attachment; filename=df_bursts.csv")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self._send(404, "{}")

    def _static(self, rel):
        """The new page's own files from web/ (no CDN - the rig is offline in the field)."""
        p = os.path.abspath(os.path.join(WEB, rel))
        if not p.startswith(os.path.abspath(WEB) + os.sep) or not os.path.isfile(p):
            return self._send(404, "not found", "text/plain")
        with open(p, "rb") as fh:
            data = fh.read()
        self.send_response(200)
        self.send_header("Content-Type", STATIC_TYPES.get(os.path.splitext(p)[1], "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _serve_file(self, path):
        if not path:
            return self._send(404, "{}")
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError:
            return self._send(404, "{}")
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
            self.send_header("Content-Length", str(size))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                shutil.copyfileobj(fh, self.wfile, 65536)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _serve_record_zip(self):
        """Download a whole capture session as one zip (stats.csv, results.jsonl, session.json, its pcaps and raw IQ)."""
        import io
        import zipfile
        from urllib.parse import urlparse, parse_qs
        want = (parse_qs(urlparse(self.path).query).get("dir") or [""])[0]
        rdir = os.path.join(self.sup.field, "records")
        path = os.path.join(rdir, os.path.basename(want))
        if not want or not os.path.isdir(path) or os.path.dirname(os.path.abspath(path)) != os.path.abspath(rdir):
            return self._send(404, "{}")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(glob.glob(os.path.join(path, "*"))):
                if os.path.isfile(f):
                    z.write(f, os.path.join(os.path.basename(path), os.path.basename(f)))
        data = buf.getvalue()
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", 'attachment; filename="%s.zip"' % os.path.basename(path))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _serve_pcap(self):
        """Download one pcap file to the browser (click a file in the list -> saves on the Mac). The name is
        matched against the real listing so only files actually in ~/field/pcap can be fetched."""
        from urllib.parse import urlparse, parse_qs
        want = (parse_qs(urlparse(self.path).query).get("name") or [""])[0]
        pdir = os.path.join(self.sup.field, "pcap")
        path = os.path.join(pdir, os.path.basename(want))     # basename: no path traversal
        if not want or not os.path.isfile(path) or os.path.dirname(os.path.abspath(path)) != os.path.abspath(pdir):
            return self._send(404, "{}")
        try:
            size = os.path.getsize(path)
            fh = open(path, "rb")
        except OSError:
            return self._send(404, "{}")
        # Stream the file instead of buffering it: IQ-laden pcaps can be large, and a single big write that the
        # browser abandons was showing up as "Check Internet connection". Send Content-Length + Connection: close
        # so the browser knows exactly how many bytes to expect and when the transfer is complete.
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.tcpdump.pcap")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
            self.send_header("Content-Length", str(size))
            self.send_header("Connection", "close")
            self.end_headers()
            try:
                shutil.copyfileobj(fh, self.wfile, 65536)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass        # the browser closed the connection mid-download; nothing to do

    def do_POST(self):
        b = self._body()
        if self.path.startswith("/api/v2/"):
            try:
                out = W.post(self.sup, self.path[len("/api/v2/"):], b)
            except Exception as e:                           # noqa: BLE001 - say what went wrong on the page
                out = {"msg": "error: %s" % e}
            return self._send(200, json.dumps(out, default=str))
        if self.path == "/api/control":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            action, job = b.get("action"), b.get("job")
            if action == "auto":
                msg = self.sup.set_auto()
            elif action == "start":
                msg = self.sup.start(job, b.get("targets", ""), b.get("opts") or {})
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
        if self.path == "/api/df_zero":
            return self._send(200, json.dumps({"msg": self.sup.df_zero(b.get("action") or "zero")}))
        if self.path == "/api/wifi_target":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            return self._send(200, json.dumps({"msg": self.sup.set_wifi_target(b)}))
        if self.path == "/api/target":
            if b.get("spacing"):
                self.sup.spacing = float(b["spacing"])
            msg = (self.sup.set_freq_target(b) if str(b.get("tech") or "").upper() in ("GSM", "NR", "UMTS")
                   else self.sup.set_manual_target(b))
            return self._send(200, json.dumps({"msg": msg}))
        if self.path == "/api/pcap_delete":
            pdir = os.path.join(self.sup.field, "pcap")
            path = os.path.join(pdir, os.path.basename(b.get("name", "")))
            ok = False
            if os.path.dirname(os.path.abspath(path)) == os.path.abspath(pdir) and os.path.isfile(path):
                try:
                    os.remove(path)
                    ok = True
                except OSError:
                    pass
            return self._send(200, json.dumps({"deleted": ok}))
        if self.path == "/api/pcap_clear":
            pdir = os.path.join(self.sup.field, "pcap")
            n = 0
            for p in glob.glob(os.path.join(pdir, "*.pcap*")):
                try:
                    os.remove(p)
                    n += 1
                except OSError:
                    pass
            return self._send(200, json.dumps({"deleted": n}))
        if self.path == "/api/record":
            if REC["on"]:
                msg = rec_stop()
            else:
                msg = rec_start(self.sup.field, b.get("label", ""))
            return self._send(200, json.dumps({"recording": REC["on"], "label": REC["label"], "msg": msg}))
        if self.path == "/api/record_delete":
            rdir = os.path.join(self.sup.field, "records")
            path = os.path.join(rdir, os.path.basename(b.get("name", "")))
            ok = False
            # don't delete the session that is still recording
            if (os.path.dirname(os.path.abspath(path)) == os.path.abspath(rdir) and os.path.isdir(path)
                    and os.path.abspath(path) != os.path.abspath(REC["dir"] or "")):
                try:
                    shutil.rmtree(path)
                    ok = True
                except OSError:
                    pass
            return self._send(200, json.dumps({"deleted": ok}))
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
    global FIELD_DIR
    FIELD_DIR = field
    sup = Supervisor(field, args.spacing)
    Handler.sup = sup
    for pid, cmd in kill_leftovers():
        C.warn("stopped a tool left running by an earlier dashboard: pid %d  %s" % (pid, cmd))

    def on_term(signum, frame):                          # pkill / systemctl stop: stop the tools too
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGHUP, on_term)
    W.MON.start()
    W.start_auto_thread(sup)
    try:
        srv = ThreadingHTTPServer((args.bind, args.port), Handler)
    except OSError as e:
        if e.errno == 98:
            sys.exit("the dashboard is ALREADY RUNNING (port %d is taken) - use that one, or stop it first:\n"
                     "  sudo fuser -k %d/tcp      then start this again" % (args.port, args.port))
        raise
    ips = []
    try:
        import subprocess
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=5).stdout
        ips = [ln.split()[3].split("/")[0] for ln in out.splitlines() if len(ln.split()) > 3 and ln.split()[1] != "lo"]
        ips.sort(key=lambda a: (not a.startswith("10.1.0."), a.startswith("169.254.")))
    except (OSError, subprocess.SubprocessError):
        pass
    C.info("field dashboard: open http://%s.local:%d on the Mac (same link every time) - or one of: %s"
           % (os.uname().nodename, args.port, "  ".join("http://%s:%d" % (a, args.port) for a in ips) or "-"))
    if ips and not any(a.startswith("10.1.0.") for a in ips):
        C.warn("this PC has no 10.1.0.x address - the Mac (10.1.0.50) cannot reach it. Fix:  sudo sh fix_ip.sh")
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

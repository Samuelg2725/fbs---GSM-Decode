"""The tools the dashboard can start (modem scans, decoders, trackers, checks) and how each one's command line is built."""
import os
import re
import sys

import dashboard.api as W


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
  "base": ["modems/calyx_scan.py", "--loop", "--pick"], "cont": True, "sdr": False,
  "target": "EARFCNs e.g. 6400 6175, or bands 20 3  -  blank = all LTE",
  "opts": [{"k": "rat_all", "label": "+2G (4G&2G)", "type": "check", "flag": "--rat", "value": "all"},
           {"k": "rat_gsm", "label": "2G only", "type": "check", "flag": "--rat", "value": "gsm"}]},
 {"k": "modem2g", "desc": "Second Calyx modem lists the 2G cells.", "label": "Modem 2G scan", "group": "Find - scan for everything around you", "family": "none",
  "base": ["modems/calyx_scan.py", "--loop", "--rat", "gsm"], "cont": True, "sdr": False, "target": None, "opts": []},
 {"k": "modem5g", "desc": "Quectel modem lists 5G cells (and 4G if ticked).", "label": "Modem 5G scan", "group": "Find - scan for everything around you", "family": "none",
  "base": ["modems/quectel_scan.py", "--loop"], "cont": True, "sdr": False, "target": None,
  "opts": [{"k": "uk", "label": "UK bands only (faster)", "type": "check", "flag": "--uk"},
           {"k": "both", "label": "+4G", "type": "check", "flag": "--rat", "value": "both"}]},
 {"k": "lte", "desc": "SDR decodes 4G cells itself: operator, cell ID, bandwidth.", "label": "LTE 4G", "group": "Find - scan for everything around you", "family": "lte",
  "base": ["lte/decode.py", "--loop", "--timing"], "cont": True, "sdr": True, "dflt": ["--uk"],
  "target": "EARFCNs 6400 6175, or 816.0 for MHz  -  blank = all UK",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "neighbours", "label": "neighbours", "type": "check", "flag": "--neighbours"},
           {"k": "nocancel", "label": "no-cancel", "type": "check", "flag": "--no-cancel"},
           {"k": "secs", "label": "secs", "type": "num", "flag": "--secs"}]},
 {"k": "gsm", "desc": "SDR decodes 2G cells itself: BSIC, operator, cell ID.", "label": "GSM 2G", "group": "Find - scan for everything around you", "family": "gsm",
  "base": ["gsm/scan.py", "--passes", "0", "--timing"], "cont": True, "sdr": True, "dflt": ["--band", "900"],
  "target": "band 900 or 1800, or ARFCNs 13 22  -  blank = 900",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "__gsm_dual"}]},
 {"k": "umts", "desc": "SDR decodes 3G cells itself: PSC, operator, LAC, cell ID.", "label": "UMTS 3G", "group": "Find - scan for everything around you", "family": "umts",
  "base": ["umts/decode.py", "--loop"], "cont": True, "sdr": True,
  "target": "UARFCNs 10737 2950, or bands I VIII  -  blank = I VIII",
  "opts": [{"k": "nosib", "label": "no SIB decode", "type": "check", "flag": "--no-sib"},
           {"k": "secs", "label": "SIB secs", "type": "num", "flag": "--sib-secs"}]},
 {"k": "nr", "desc": "SDR finds 5G sync blocks: PCI and beams.", "label": "5G NR", "group": "Find - scan for everything around you", "family": "nr",
  "base": ["nr/decode.py", "--loop", "--timing"], "cont": True, "sdr": True,
  "target": "bands n78 n1 n3, or 3549.12 for MHz  -  blank = UK bands",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "raster", "label": "raster-only", "type": "check", "flag": "--raster-only"}]},
 {"k": "wifi", "desc": "SDR lists Wi-Fi access points and their channels.", "label": "Wi-Fi APs", "group": "Find - scan for everything around you", "family": "wifi",
  "base": ["wifi/decode.py", "--loop", "--timing"], "cont": True, "sdr": True,
  "target": "channels 1 6 11, or bands 2.4 5  -  blank = all",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 # ---- camp on ONE target continuously (the base for direction finding) --------------------------------------
 {"k": "lte_track", "desc": "Stays on one or more 4G EARFCNs: quick check of the known cells each cycle (~0.4 s), full search for new ones every 10. Decode only - no bearing (use Direction find for that).", "label": "LTE track carrier", "group": "Track - stay on one target",
  "family": "lte", "base": ["lte/track.py"], "cont": True, "sdr": True, "need_target": True,
  "target": "EARFCNs e.g. 6400 6300 - one or more (required)",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "saveiq", "label": "save all IQ", "type": "check", "flag": "--save-iq", "value": "all"}]},
 {"k": "gsm_track", "desc": "Stays on one or more 2G ARFCNs: one = decodes it nonstop; several = visits each in turn, a quick sync check each visit and a full Cell ID decode every 10.", "label": "GSM track cell", "group": "Track - stay on one target",
  "family": "gsm", "base": ["gsm/scan.py", "--track"], "cont": True, "sdr": True, "need_target": True,
  "target": "ARFCNs e.g. 13 22 975 - one or more (required)",
  "opts": [{"k": "full_every", "label": "full decode every N", "type": "num", "flag": "--full-every"}]},
 {"k": "nr_track", "desc": "Stays on one or more 5G SSB frequencies: quick PCI check each cycle (~0.2 s) with beams and SNR, full decode every 10. Decode only - no bearing.", "label": "5G track", "group": "Track - stay on one target",
  "family": "nrtrack", "base": ["nr/track.py"], "cont": True, "sdr": True, "need_target": True,
  "target": "NR-ARFCNs e.g. 628032, or 628032:32 to follow PCI 32 straight away (required)",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"},
           {"k": "full_every", "label": "full every N", "type": "num", "flag": "--full-every"}]},
 {"k": "wifi_watch", "desc": "Lists every device talking: give channel(s), a network name, both, or neither (= hop every channel). Channels 1-14 are 2.4 GHz, higher are 5 GHz.", "label": "Wi-Fi watch", "group": "Track - stay on one target",
  "family": "wifi_watch", "base": ["wifi/watch.py"], "cont": True, "sdr": True,
  "target": "channel(s) e.g. 6 36, and/or network name e.g. HomeNet  -  blank = every channel",
  "opts": [{"k": "band6", "label": "6 GHz", "type": "check", "flag": "--band", "value": "6"},
           {"k": "bssid", "label": "BSSID", "type": "text", "flag": "--bssid"}]},
 # ---- modem + SDR together ----------------------------------------------------------------------------------
 {"k": "compare", "desc": "Modem and SDR scan the same 4G channels - shows what each one saw.", "label": "Compare 4G (modem+SDR)", "group": "Check - modem and SDR side by side", "family": "earfcn",
  "base": ["tools/compare_scan.py", "--rat", "lte", "--loop"], "cont": True, "sdr": True,
  "target": "EARFCNs e.g. 6300 6400  -  blank = UK list + what the modem heard",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 {"k": "compare_gsm", "desc": "Same, for 2G.", "label": "Compare 2G (modem+SDR)", "group": "Check - modem and SDR side by side", "family": "arfcn",
  "base": ["tools/compare_scan.py", "--rat", "gsm", "--loop"], "cont": True, "sdr": True,
  "target": "ARFCNs e.g. 13 22 975  -  blank = what the modem heard, else band 900", "opts": []},
 {"k": "compare_both", "desc": "Same, for 2G and 4G together.", "label": "Compare 2G+4G (modem+SDR)", "group": "Check - modem and SDR side by side", "family": "mixed",
  "base": ["tools/compare_scan.py", "--rat", "both", "--loop"], "cont": True, "sdr": True,
  "target": "mix 4G + 2G, e.g. 6300 6400 g13 g975  -  blank = UK 4G list + what the modem heard on 2G",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 {"k": "sync", "desc": "Checks the modem's cell and the SDR's cell are really the same tower.", "label": "Sync check (same cell)", "group": "Check - modem and SDR side by side", "family": "synctgt",
  "base": ["tools/sync_check.py"], "cont": False, "sdr": True, "need_target": True,
  "target": "EARFCN 6300, cell 6300:21, or 2G g13  (required)",
  "opts": [{"k": "dual", "label": "both ant", "type": "check", "flag": "--dual"}]},
 {"k": "modem_timing", "desc": "Times how fast the modems scan each band.", "label": "Modem timing (2G+4G)", "group": "Check - modem and SDR side by side", "family": "none",
  "base": ["modems/timing.py"], "cont": True, "sdr": False, "target": None,
  "opts": [{"k": "perband", "label": "per-band", "type": "check", "flag": "--per-band"}]},
 {"k": "gps", "desc": "GPS + heading from the ZED-F9R on USB. Starts by itself when the board is plugged in. Puts the rig's position and heading on every DF reading (~/field/df_fixes.csv) so bearings become compass bearings and gps/locate.py can cross them. 'simulate' = a made-up drive, no board.", "label": "GPS + heading (ZED-F9R)", "group": "Check - DF hardware", "family": "none", "base": ["gps/reader.py"], "cont": True, "sdr": False, "target": None, "opts": [{"k": "sim", "label": "simulate", "type": "check", "flag": "--sim"}, {"k": "port", "label": "port", "type": "text", "flag": "--port"}]},
 {"k": "coherence", "blade_only": True, "desc": "Bench test for direction finding with ONE blade: TX1 -> splitter -> RX1 + RX2 (50-ohm caps on spare splitter outputs, no antennas). Checks frequency lock, drift, phase offset and jitter. 'watch min' logs thermal phase drift for that many minutes.", "label": "Phase coherence (1 blade)", "group": "Check - DF hardware", "family": "none",
  "base": ["df/coherence.py"], "cont": False, "sdr": True, "target": None,
  "opts": [{"k": "mhz", "label": "MHz", "type": "num", "flag": "--mhz"},
           {"k": "watch", "label": "watch min", "type": "num", "flag": "--watch"}]},
 # ---- neighbours & signal -----------------------------------------------------------------------------------
 {"k": "gsm_neigh", "desc": "Reads a 2G cell's neighbour list.", "label": "GSM neighbours", "group": "Extras", "family": "gsm",
  "base": ["gsm/neighbours.py"], "cont": False, "sdr": True, "need_target": True,
  "target": "one ARFCN e.g. 13  (required)",
  "opts": [{"k": "follow", "label": "follow", "type": "check", "flag": "--follow"}]},
 {"k": "spectrum", "desc": "Quick look at signal levels across the bands.", "label": "Spectrum check", "group": "Extras", "family": "none",
  "base": ["tools/spectrum_check.py"], "cont": False, "sdr": True, "target": None, "opts": []},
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
        base = ["gsm/dual.py"] + base[1:]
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

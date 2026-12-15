"""Recording a test: pcaps, IQ and a snapshot of the state into one folder."""
import glob
import json
import os
import re
import shutil
import socket
import time

import core.common as C


REC = {"on": False, "dir": None, "label": "", "started": 0.0, "pcaps": set(), "iq": set(), "rows": 0, "logstart": {}}

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")              # strip terminal colour codes for the web view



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

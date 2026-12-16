"""Decode and DF timing lines from the tool logs -> one timing table."""
import os
import re

import dashboard.terminal as DB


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
    """Parse the timing/stability lines the tools already print (df/blade.py --timing, lte/decode.py --timing) into
    named figures that can be read at a glance - last value plus median over the recent window - rather than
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

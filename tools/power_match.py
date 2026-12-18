#!/usr/bin/env python3
"""How well the SDR's power matches the modem's, from the pairs the decode service saves.

  python3 tools/power_match.py                 # the 4G RSRP match (SDR RSRP vs modem RSRP), per band and gain
  python3 tools/power_match.py --level         # the older whole-channel level match (2G / 3G / 5G and starting gain)
  python3 tools/power_match.py --last 30       # also the last 30 pairs: modem dBm, SDR dBm, difference

Each pair = the same cell measured by the modem (RSRP, dBm) and by the blade (RSRP in dBFS at a known gain).
SDR dBm = SDR RSRP - gain - offset. The offset is learned per band, and per 10 dB gain step when that step has
3 pairs (so it holds if the blade's gain is not exactly 1 dB per step). The report says:
  * offset per band and its spread (half the middle 50%) - small spread = the two agree well;
  * offset per gain step - if these differ by more than ~2 dB, the gain matters and the per-step offsets are used;
  * the same per cell - two cells of one band with different offsets look like "gain matters" in the band row;
  * how far SDR dBm lands from the modem's dBm with the learned offsets (the error you would see on the dashboard).
To get pairs across many gains quickly: Decode page -> tick "power test (gain sweep)" -> Save, put a few cells the
modems hear on the decode list, leave it 10+ minutes (standing still is best), then run this. Untick it after.
"""
import argparse
import csv
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import core.gain_learn as G                               # noqa: E402


def read(kind):
    try:
        with open(G.pairs_path(kind)) as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def report(kind, last=0, out=print):
    rows = read(kind)
    what = "4G RSRP (cell's own power)" if kind == "rsrp" else "channel level"
    if not rows:
        out("No %s pairs yet (%s). Run the decode service next to the modems first." % (what, G.pairs_path(kind)))
        return 1
    m = G.model(kind=kind)
    out("%s match: %d pairs in %s\n" % (what, len(rows), G.pairs_path(kind)))
    out("%-8s %6s %9s %8s   %s" % ("band", "pairs", "offset", "spread", "offset per 10 dB gain step (pairs)"))
    for band, b in sorted(m.items()):
        steps = b.get("by_gain") or {}
        used = [s["offset"] for s in steps.values() if s["n"] >= G.MIN_PAIRS]
        swing = (max(used) - min(used)) if len(used) > 1 else 0.0
        out("%-8s %6d %8.1f %7.1f    %s%s" % (band, b["n"], b["offset"], b["spread"],
                                             "  ".join("%d dB: %.1f (%d)" % (k, s["offset"], s["n"]) for k, s in steps.items()),
                                             ("   <- steps differ %.1f dB (see per cell)" % swing) if swing > 2 else ""))
    cells = {}                                   # the same split per cell: a cell offset by itself is not the gain
    for r in rows:
        try:
            off = float(r["level_dbfs"]) - float(r["gain"]) - float(r["modem_dbm"])
            cells.setdefault((r["band"], r["chan"], r["id"]), {}).setdefault(G.gain_step(float(r["gain"])), []).append(off)
        except (KeyError, TypeError, ValueError):
            continue
    worst, who = 0.0, ""
    for (band, chan, cid), st in cells.items():       # the gain verdict from each cell alone, steps with 5+ pairs
        used = [statistics.median(v) for v in st.values() if len(v) >= 5]
        if len(used) > 1 and max(used) - min(used) > worst:
            worst, who = max(used) - min(used), "%s %s PCI %s" % (band, chan, cid)
    if cells:
        out("\nper cell (offset per gain step, pairs) - if cells in one band differ, it is the cell, not the gain:")
        for (band, chan, cid), st in sorted(cells.items()):
            allv = [v for vs in st.values() for v in vs]
            out("  %-8s %-6s %-5s %5d  %6.1f    %s" % (band, chan, cid, len(allv), statistics.median(allv), "  ".join(
                "%d dB: %.1f (%d)" % (k, statistics.median(v), len(v)) for k, v in sorted(st.items()))))
    errs, band_only = [], []
    for r in rows:
        try:
            band, g = r["band"], float(r["gain"])
            rel = float(r["level_dbfs"]) - g
            sdr = rel - G.offset_for(m[band], g, r["chan"], r["id"])      # what the dashboard shows
            errs.append((r, sdr, sdr - float(r["modem_dbm"])))
            band_only.append(abs(rel - G.offset_for(m[band], g) - float(r["modem_dbm"])))
        except (KeyError, TypeError, ValueError):
            continue
    if errs:
        e, b = sorted(abs(x[2]) for x in errs), sorted(band_only)
        out("\nSDR dBm vs modem dBm (%d pairs):" % len(e))
        out("  band offsets only:              median %.1f dB apart, 90%% within %.1f dB" % (
            statistics.median(b), b[int(0.9 * (len(b) - 1))]))
        out("  with each cell's own offset:    median %.1f dB apart, 90%% within %.1f dB   <- what the dashboard shows" % (
            statistics.median(e), e[int(0.9 * (len(e) - 1))]))
        out("  (a cell uses its own offset once it has %d pairs; the modem's own reading wobbles a few dB too)" %
            G.CELL_MIN_PAIRS)
        out("Gain %s: within one cell the offset changes by at most %.1f dB between gain steps%s." % (
            "MATTERS" if worst > 3 else "barely matters", worst, " (%s)" % who if who else ""))
    if last and errs:
        out("\n%-20s %-6s %-6s %5s %6s %9s %8s %6s" % ("utc", "band", "chan", "id", "gain", "modem dBm", "SDR dBm", "diff"))
        for r, sdr, d in errs[-last:]:
            out("%-20s %-6s %-6s %5s %6s %9s %8.1f %+6.1f" % (r["utc"][:19], r["band"], r["chan"], r["id"], r["gain"],
                                                            r["modem_dbm"], sdr, d))
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--level", action="store_true", help="the whole-channel level pairs instead of 4G RSRP")
    ap.add_argument("--last", type=int, default=0, help="also list the last N pairs")
    a = ap.parse_args()
    return report("level" if a.level else "rsrp", a.last)


if __name__ == "__main__":
    sys.exit(main())

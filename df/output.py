"""What the DF tools write and print: per-burst CSV rows, stats lines, the text dial."""
import math
import os
import time

import numpy as np

import core.common as C
from df.consts import GSM_FS
from df.gate.wifi import WifiDF


def _print_stats(stats, heartbeat=False):
    """Stress / stability summary of a PCI-gated DF run: how steady the lock and the bearing have been. Printed
    every minute while running and once at the end - the numbers to read after a drive/walk around the city."""
    import statistics
    up = max(1e-6, time.time() - stats["t0"])
    n = stats["readings"]
    conf = statistics.median(stats["conf"]) if stats["conf"] else float("nan")
    jit = statistics.median(stats["jitter"]) if stats["jitter"] else float("nan")
    C.info("  stability (%s): up %.0f s  %d readings (%.1f/s)  acquired %dx  not-seen %dx  clone-flags %dx  "
           "median confidence %.2f  median jitter +-%.0f deg"
           % ("heartbeat" if heartbeat else "summary", up, n, n / up, stats["acquired"], stats["notseen"],
              stats["clone"], conf, jit))



def _cell_bursts_writer(args):
    """Open ~/field/df_bursts.csv (same file and columns as the Wi-Fi per-burst rows) for the cell's sync bursts."""
    if not args.csv:
        return None
    path = os.path.join(os.path.dirname(os.path.expanduser(args.csv)) or ".", "df_bursts.csv")
    new = not os.path.exists(path)
    fh = open(path, "a")
    if new:
        fh.write(WifiDF.BURST_HDR)
    return fh



def _write_cell_bursts(fh, args, pci, freq_mhz, inst_list, t_first, spacing, lam, cal_phase):
    """One row per 5 ms sync burst (PSS, ~71 us) of each instance of the target PCI: its on-air time, strength
    over the floor, its own bearing from the two antennas' correlation, and the delay to its bearing coming out.
    A second instance (same PCI, other timing = possible clone) is labelled sync#2."""
    if fh is None or t_first is None:
        return
    import lte.sync as S
    now = time.time()
    rows = []
    half = S.FS * 0.005                            # PSS comes twice a 10 ms frame (subframes 0 and 5)
    for k, inst in enumerate(inst_list):
        occ = inst.get("occ") or []
        # Some towers send the two sync bursts of each frame from different transmit antennas, so alternate bursts
        # arrive at different strengths and bearings. Split them by which half-frame they fall in and name the
        # halves by strength ("strong" / "weak"), which stays the same from one capture to the next.
        par = [int(round((o[0] - occ[0][0]) / half)) % 2 for o in occ] if occ else []
        name = {0: "", 1: ""}
        if par.count(0) >= 2 and par.count(1) >= 2:
            m = [float(np.median([o[3] for o, q in zip(occ, par) if q == g])) for g in (0, 1)]
            hi = 0 if m[0] >= m[1] else 1
            name = {hi: " strong", 1 - hi: " weak"}
        for (i, a, b, snr), q in zip(occ, par):
            cross = np.conj(a) * b
            dphi = math.atan2(cross.imag, cross.real) - cal_phase
            dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
            br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
            t_b = t_first + i / S.FS
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t_b)) + ".%06d" % int((t_b % 1) * 1e6)
            rows.append((t_b, "%s,lte:%d:%d,LTE,%d,PSS,sync%s,,%.0f,71,%.1f,%.2f,,%.4f,%.0f,capture\n" % (
                stamp, args.earfcn, pci, args.earfcn, ("" if k == 0 else "#%d" % (k + 1)) + name[q], (t_b % 1) * 1e6, snr, br,
                dphi, (now - t_b) * 1e3)))
    rows.sort()
    fh.write("".join(r[1] for r in rows))
    fh.flush()



def _write_nr_bursts(fh, nr_arfcn, pci, freq_mhz, bursts, t_first, rate, mode="capture"):
    if fh is None or t_first is None:
        return
    now = time.time()
    lines = []
    for b in bursts:
        t_b = t_first + b["t"] / rate
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t_b)) + ".%06d" % int((t_b % 1) * 1e6)
        dur = 4 * (256 + 18) / rate * 1e6
        lines.append("%s,nr:%d:%d,NR,%d,SSB,beam %d,,%.0f,%.0f,%.1f,%.2f,%.2f,%.4f,%.0f,%s\n" % (
            stamp, nr_arfcn, pci, nr_arfcn, b.get("beam", 1), (t_b % 1) * 1e6, dur, b["snr"], b["bearing"],
            b["coh"], b["dphi"], (now - t_b) * 1e3, mode))
    fh.write("".join(lines))
    fh.flush()



def _write_gsm_bursts(fh, arfcn, bsic, bursts, t_first, mode="capture"):
    if fh is None or t_first is None:
        return
    now = time.time()
    lines = []
    for b in bursts:
        t_b = t_first + b["t"] / GSM_FS
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t_b)) + ".%06d" % int((t_b % 1) * 1e6)
        tag = "" if b.get("inst", 1) == 1 else " sync#%d" % b["inst"]
        lines.append("%s,gsm:%d:%d,GSM,%d,%s,%s%s,,%.0f,546,%.1f,%.2f,%.2f,%.4f,%.0f,%s\n" % (
            stamp, arfcn, bsic, arfcn, b["kind"], b["kind"], tag, (t_b % 1) * 1e6, b["snr"], b["bearing"],
            b["coh"], b["dphi"], (now - t_b) * 1e3, mode))
    fh.write("".join(lines))
    fh.flush()



def _write_umts_bursts(fh, uarfcn, psc, bursts, t_first, rate, mode="capture"):
    if fh is None or t_first is None:
        return
    now = time.time()
    lines = []
    for b in bursts:
        t_b = t_first + b["t"] / rate
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t_b)) + ".%06d" % int((t_b % 1) * 1e6)
        tag = "" if b.get("inst", 1) == 1 else " cell#%d" % b["inst"]
        lines.append("%s,umts:%d:%d,UMTS,%d,CPICH,frame%s,,%.0f,10000,%.1f,%.2f,%.2f,%.4f,%.0f,%s\n" % (
            stamp, uarfcn, psc, uarfcn, tag, (t_b % 1) * 1e6, b["snr"], b["bearing"], b["coh"], b["dphi"],
            (now - t_b) * 1e3, mode))
    fh.write("".join(lines))
    fh.flush()

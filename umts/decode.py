#!/usr/bin/env python3
"""3G (UMTS) cell identity decoder for the BladeRF.

  python3 umts/decode.py                       # 3G bands I (2100) and VIII (900)
  python3 umts/decode.py --bands I             # one band (I II III IV V VIII XIX)
  python3 umts/decode.py --uarfcn 10737 2950   # just these channels (DL UARFCN)
  python3 umts/decode.py --loop                # again and again; cells already identified are only re-checked
  python3 umts/decode.py --no-sib              # find cells (PSC, Ec/Io) without reading their identity
  python3 umts/decode.py --selftest            # synthetic 3G cells through the whole decoder (no radio)

What it does:
  1. records each band in ~21 MHz steps at 30.72 Msps (gain set automatically, remembered per step) and looks
     for 5 MHz carriers on the 200 kHz channel raster;
  2. on each carrier: slot timing from the primary sync channel (P-SCH, the same in every cell), frequency
     error, then which of the 512 primary scrambling codes (PSC) and where the frame starts - from the pilot
     (CPICH) - for every cell heard on that carrier (several cells can share one);
  3. records each carrier for --sib-secs (1.4 s), follows every cell's timing and frequency frame by frame,
     despreads its broadcast channel (P-CCPCH), decodes the BCH blocks (Viterbi + CRC) and puts the system
     information back together: MIB -> operator (MCC-MNC), SIB1 -> LAC / RAC, SIB3 -> Cell ID (28 bits =
     RNC-ID x 65536 + C-ID).

Results: a table and ~/field/umts_cells.csv (the dashboard's Cells table and targets read it).
Run from the repository folder (sudo for the radio).
"""
import argparse
import os
import sys
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", str(max(1, (os.cpu_count() or 4) - 1)))
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 umts/decode.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
import umts.phy as U                                 # noqa: E402
import umts.rrc as R                                 # noqa: E402

FS_SCAN = 30.72e6
LIF = 0.6e6
CARRIER_HALF = 2.5e6                                 # a 3G carrier's half width (with its roll-off and some margin)
USABLE_HALF = 0.9 * FS_SCAN / 2 - LIF - 0.2e6        # 13.0 MHz either side of the recording's centre
TUNE_STEP = 2 * (USABLE_HALF - CARRIER_HALF)         # every carrier lies fully inside one recording
DEFAULT_BANDS = ["I", "VIII"]
SIB_SCHEDULE = [(0, 8, "masterInformationBlock"), (2, 32, "systemInformationBlockType1"),
                (10, 32, "systemInformationBlockType3")]


# ------------------------------------------------------------------------------------------ plan / radio
def tune_plan(band, uarfcns=None):
    """[(centre Hz, [UARFCNs whose carrier lies fully inside that recording])]."""
    w = USABLE_HALF - CARRIER_HALF
    chans = sorted(uarfcns or U.band_uarfcns(band), key=U.uarfcn_mhz)
    plan, todo = [], list(chans)
    while todo:
        lo = U.uarfcn_mhz(todo[0]) * 1e6
        fc = lo if uarfcns else min(lo + w, (lo + U.uarfcn_mhz(todo[-1]) * 1e6) / 2 if
                                    U.uarfcn_mhz(todo[-1]) * 1e6 - lo <= 2 * w else lo + w)
        inside = [u for u in todo if abs(U.uarfcn_mhz(u) * 1e6 - fc) <= w + 1]
        plan.append((fc, inside))
        todo = [u for u in todo if u not in inside]
    return plan


def record(args, fc, rate, secs):
    """Recording at fc (gain from memory, adjusted automatically) -> complex64 array or None."""
    import lte.decode as L
    key = "umts_%d" % int(round(fc / 1e5))
    mem = L.carrier_memory().get(key, {})
    args.gain_now = float(mem.get("gain", args.gain))
    args.dual = False
    keep = args.secs
    args.secs = secs
    try:
        x1, _x2 = L.record(args, fc / 1e6, rate)
        x1, _x2 = L.auto_gain(args, fc / 1e6, rate, x1, None)
    finally:
        args.secs = keep
    if x1 is None:
        return None
    L.remember_carrier(key, 0, args.gain_now)
    return x1.astype(np.complex64)


# ------------------------------------------------------------------------------------------ carriers
def carrier_candidates(X, fs, fc, uarfcns, thr_db=3.0):
    """UARFCNs worth a sync search: the power within the carrier's 3.84 MHz is thr_db above the recording's
    floor, and the highest within +-600 kHz (a carrier spans many 200 kHz raster steps)."""
    n = len(X)
    p = np.abs(np.fft.fftshift(X)) ** 2
    f = np.fft.fftshift(np.fft.fftfreq(n, 1 / fs))
    nb = int(round(fs / 100e3))                              # 100 kHz bins
    m = n // nb * nb
    pb = p[:m].reshape(nb, -1).mean(axis=1)
    fb = f[:m].reshape(nb, -1).mean(axis=1)
    usable = np.abs(fb) < 0.9 * fs / 2 - LIF
    floor = np.percentile(pb[usable], 10) + 1e-30
    box = {}
    for u in uarfcns:
        off = U.uarfcn_mhz(u) * 1e6 - fc
        sel = np.abs(fb - off) < 1.9e6
        if sel.sum() < 10:
            continue
        box[u] = float(pb[sel].mean() / floor)
    out = []
    for u, v in box.items():
        if 10 * np.log10(v) < thr_db:
            continue
        if all(v >= box.get(u + d, 0) for d in (-3, -2, -1, 1, 2, 3)):
            out.append((u, v))
    # a flat-topped carrier has a plateau: also try the raster steps beside the best one
    tries = set()
    for u, _v in out:
        for d in (-2, -1, 0, 1, 2):
            if u + d in box and 10 * np.log10(box[u + d]) >= thr_db:
                tries.add(u + d)
    return sorted(tries), box


def detect_cells(y, args, max_cells=6):
    """Cells on one carrier (y: matched-filtered baseband at 7.68 Msps). -> list of dict(psc, t, k, cfo, ecio,
    score): t = sample where a slot starts (slot number k of its frame)."""
    cells = []
    for pk in U.psch_search(y, max_cells=max_cells, thr=args.psch_min):
        t = pk["t"]
        cfo = U.psch_cfo(y[:min(len(y), 40 * U.SLOT * U.OS + t)], t)
        nsl = min(6, (len(y) - t) // (U.SLOT * U.OS) - 1)
        if nsl < 2:
            continue
        seg = U.derotate(y[t:t + nsl * U.SLOT * U.OS], cfo, t0=t)[::U.OS]
        res = U.code_search(seg, nslots=nsl, exclude=[c["psc"] for c in cells])
        if res is None:
            continue
        psc, k, score = res
        if args.debug:
            C.info("    P-SCH peak at %d (x%.0f), CFO %+.0f Hz -> PSC %d (x%.1f)" % (t, pk["score"], cfo, psc,
                                                                                 score))
        if score < args.code_min:
            continue
        code = U.primary_code(psc)
        start = (k * U.SLOT) % U.FRAME
        ch = seg[:nsl * U.SLOT]
        cp = (ch * np.conj(np.roll(code, -start)[:len(ch)])).reshape(-1, 256).sum(axis=1)
        ec = float(np.mean(np.abs(cp) ** 2) / (2 * 256 ** 2))
        io = float(np.mean(np.abs(ch) ** 2)) + 1e-30
        cells.append(dict(psc=psc, t=t, k=k, cfo=float(cfo), score=score, ecio=10 * np.log10(ec / io + 1e-12),
                          rscp=10 * np.log10(ec + 1e-20), psch=pk["score"]))
    return cells


# ------------------------------------------------------------------------------------------ BCH
def follow_cell(y, cell, args):
    """Track the cell frame by frame through the whole recording -> list of (soft bits of a frame, snr)."""
    code = U.primary_code(cell["psc"])
    nfr = U.FRAME * U.OS
    pos = cell["t"] + ((15 - cell["k"]) % 15) * U.SLOT * U.OS     # first frame start
    if pos >= nfr:
        pos -= nfr
    cfo = cell["cfo"]
    frames, drift = [], 0.0
    pad = 16
    while pos + nfr + pad + 8 < len(y):
        if pos - pad < 0:
            frames.append(None)
            pos += nfr
            continue
        d, _e = U.cpich_timing(y, int(round(pos)), code, span=2, nsym=60)
        pos = int(round(pos)) + d
        a = int(np.floor(pos)) - pad
        seg = U.derotate(y[a:a + nfr + 2 * pad], cfo, t0=a)
        seg = U.frac_shift(seg, pos - np.floor(pos))           # advance by the fraction of a sample
        chips = seg[pad:pad + nfr:U.OS]
        cp, pc = U.despread_frame(chips, code)
        # residual frequency error from the pilot's phase across the frame (symbol to symbol)
        df = np.angle(np.sum(cp[1:] * np.conj(cp[:-1]))) / (2 * np.pi * 256 / U.CHIP)
        cfo += 0.5 * df
        soft, snr = U.frame_softbits(cp, pc)
        frames.append((soft, snr))
        drift = 0.8 * drift + 0.2 * d
        pos += nfr + drift
    cell["cfo_end"] = cfo
    return frames


def decode_bch(frames, cell, args):
    """Decode every TTI (two frames, even SFN first - tried both ways) and gather the system information."""
    col = R.SibCollector()
    ok = tried = 0
    parity = None
    for p in (0, 1):                                   # which frame pairing starts a TTI: the CRC says
        good = 0
        for f in range(p, min(len(frames) - 1, p + 8), 2):
            if frames[f] and frames[f + 1]:
                _tb, c = U.bch_decode(frames[f][0], frames[f + 1][0])
                good += c
        if good:
            parity = p
            break
    if parity is None:
        cell["status"] = "BCH not decoded (%d frames)" % len(frames)
        cell["bch"] = "0/%d" % (len(frames) // 2)
        return col
    first_sfn = None
    for f in range(parity, len(frames) - 1, 2):
        if not (frames[f] and frames[f + 1]):
            continue
        tried += 1
        tb, c = U.bch_decode(frames[f][0], frames[f + 1][0])
        if not c:
            continue
        ok += 1
        sfn = col.add_block(tb)
        if sfn is not None and first_sfn is None:
            first_sfn = (sfn - f) % 4096
    cell["bch"] = "%d/%d" % (ok, tried)
    cell["sfn0"] = first_sfn
    snrs = [fr[1] for fr in frames if fr]
    cell["snr"] = 10 * np.log10(np.median(snrs)) if snrs else None
    return col


def identify(y, cells, args, found=None):
    """Read the identity of the cells in a long recording (y at 7.68 Msps). found: {psc: cell} already detected
    in this recording (else they are searched for again)."""
    if found is None:
        found = {c["psc"]: c for c in detect_cells(y[:int(0.07 * U.FS)], args)}
    for cell in cells:
        again = found.get(cell["psc"])
        if again is None:
            cell["status"] = "not found again in the longer recording"
            continue
        C.status("  PSC %d: following %d frames, decoding the BCH..." % (cell["psc"], len(y) // (U.FRAME * U.OS)))
        frames = follow_cell(y, dict(again), args)
        col = decode_bch(frames, cell, args)
        C.clear_status()
        x = col.decoded() if col.messages else {}
        cell["ident"] = x
        if x.get("cell_id") is not None and x.get("mcc"):
            cell["status"] = "decoded"
        elif col.messages:
            need = [n for n in ("MIB", "SIB1", "SIB3") if n not in x.get("sibs", [])]
            cell["status"] = "%s not heard in %.1f s" % ("/".join(need), args.sib_secs) if need else "partly"
        elif "status" not in cell:
            cell["status"] = "BCH not decoded"


# ------------------------------------------------------------------------------------------ scan
def scan_band(args, band, uarfcns=None, signal=None, known=None, plan=None):
    plan = plan or tune_plan(band, uarfcns)
    C.heading("3G band %s   %s   %d recording%s" % (
        band, "UARFCN %s" % " ".join(map(str, uarfcns)) if uarfcns else "%.1f-%.1f MHz" % (
            U.uarfcn_mhz(U.BAND_DL[band][0]), U.uarfcn_mhz(U.BAND_DL[band][1])), len(plan),
        "" if len(plan) == 1 else "s"))
    found = []
    for fc, chans in plan:
        t0 = time.time()
        C.status("  %.1f MHz: recording..." % (fc / 1e6))
        x = signal("scan", fc) if signal else record(args, fc, FS_SCAN, args.secs)
        if x is None:
            C.warn("  %.1f MHz: recording failed" % (fc / 1e6))
            continue
        X = np.fft.fft(x)
        tries, _box = carrier_candidates(X, FS_SCAN, fc, chans)
        if uarfcns:
            tries = sorted(set(tries) | set(chans))
        C.status("  %.1f MHz: %d raster position%s to search..." % (fc / 1e6, len(tries), "" if len(tries) == 1
                                                                     else "s"))
        carriers = {}
        for u in tries:
            y = U.crop_baseband(X, FS_SCAN, U.uarfcn_mhz(u) * 1e6 - fc)
            cells = detect_cells(y, args)
            for c in cells:
                prev = carriers.get(c["psc"])
                if prev is None or c["score"] > prev["score"]:
                    c["uarfcn"] = u
                    carriers[c["psc"]] = c
        C.clear_status()
        by_u = {}
        for c in carriers.values():
            by_u.setdefault(c["uarfcn"], []).append(c)
        if not by_u:
            print(C.c("  %.1f MHz: no 3G carrier  (%.1f s)" % (fc / 1e6, time.time() - t0), "grey"), flush=True)
        for u, cells in sorted(by_u.items()):
            cells.sort(key=lambda c: -c["ecio"])
            for c in cells:
                c["mhz"] = U.uarfcn_mhz(u)
                c["band"] = band
            todo = [c for c in cells if not (known and known.get((u, c["psc"]), {}).get("ident", {}).get("cell_id")
                                             is not None)]
            for c in cells:
                if c not in todo:
                    c.update({k: v for k, v in known[(u, c["psc"])].items() if k in ("ident", "status", "bch")})
                    c["status"] = "known (identity from an earlier pass)"
            if todo and not args.no_sib:
                C.status("  UARFCN %d: recording %.1f s for the system information..." % (u, args.sib_secs))
                xl = signal("sib", U.uarfcn_mhz(u) * 1e6) if signal else record(args, U.uarfcn_mhz(u) * 1e6, U.FS,
                                                                                  args.sib_secs)
                if xl is None:
                    for c in todo:
                        c["status"] = "long recording failed"
                else:
                    y = U.to_baseband(xl, U.FS, 0.0)
                    identify(y, todo, args)
            for c in cells:
                show_cell(c)
            found += cells
    return found


def show_cell(c):
    x = c.get("ident") or {}
    head = "  UARFCN %-5d %8.1f MHz  PSC %-3d  Ec/Io %5.1f dB" % (c["uarfcn"], c["mhz"], c["psc"], c["ecio"])
    if x.get("mcc"):
        op = C.operator(x["mcc"], x["mnc"]) or ""
        bits = ["%s %s-%s" % (op or "?", x["mcc"], x["mnc"])]
        if x.get("lac") is not None:
            bits.append("LAC %d" % x["lac"])
        if x.get("cell_id") is not None:
            bits.append("Cell ID %d (RNC %d, C-ID %d)" % (x["cell_id"], x["rnc"], x["cid"]))
        col = "green" if c.get("status") == "decoded" else "yellow"
        print("%s  %s  %s%s" % (head, C.c(c.get("status", ""), col), "  ".join(bits),
                                C.c("  BCH %s" % c.get("bch", ""), "grey")), flush=True)
    else:
        print("%s  %s%s" % (head, C.c(c.get("status") or ("found" if c.get("status") is None else ""), "yellow"),
                            C.c("  BCH %s" % c["bch"], "grey") if c.get("bch") else ""), flush=True)


def summary(cells, t_all):
    t = C.Table(["UARFCN", "MHz", "Band", "PSC", "Ec/Io", "Operator", "MCC-MNC", "LAC", "RAC", "Cell ID", "RNC",
                 "C-ID", "Status"],
                align={k: "right" for k in ("UARFCN", "MHz", "PSC", "Ec/Io", "LAC", "RAC", "Cell ID", "RNC", "C-ID")})
    for c in sorted(cells, key=lambda c: (c["uarfcn"], c["psc"])):
        x = c.get("ident") or {}
        t.add([c["uarfcn"], "%.1f" % c["mhz"], c["band"], c["psc"], "%.1f" % c["ecio"],
               C.op_cell(C.operator(x["mcc"], x["mnc"])) if x.get("mcc") else "-",
               "%s-%s" % (x["mcc"], x["mnc"]) if x.get("mcc") else "-", x.get("lac", "-"), x.get("rac", "-"),
               (x["cell_id"], "green+bold") if x.get("cell_id") is not None else "-", x.get("rnc", "-"),
               x.get("cid", "-"), c.get("status", "found")])
    t.show("3G cells found: %d, Cell ID decoded: %d   (%.0f s)" % (
        len(cells), sum(1 for c in cells if (c.get("ident") or {}).get("cell_id") is not None), time.time() - t_all))


CSV_HEAD = ("utc,uarfcn,mhz,band,psc,ecio,rscp_dbfs,operator,mcc,mnc,lac,rac,cell_id,rnc,cid,sibs,bch,status,pass\n")


def write_csv(path, cells):
    path = os.path.expanduser(path)
    if path.startswith("~/field") or "/field/" in path:
        path = os.path.join(C.field_dir(), os.path.basename(path)) if hasattr(C, "field_dir") else path
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a") as fh:
        if new:
            fh.write(CSV_HEAD)
        for c in cells:
            x = c.get("ident") or {}
            fh.write("%s,%d,%.1f,%s,%d,%.1f,%.1f,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s\n" % (
                C.utc_iso(), c["uarfcn"], c["mhz"], c["band"], c["psc"], c["ecio"], c["rscp"],
                C.operator(x["mcc"], x["mnc"]) if x.get("mcc") else "", x.get("mcc", ""), x.get("mnc", ""),
                x.get("lac", ""), x.get("rac", ""), x.get("cell_id", ""), x.get("rnc", ""), x.get("cid", ""),
                " ".join(x.get("sibs", [])), c.get("bch", ""), (c.get("status") or "").replace(",", ";"),
                c.get("pass", "")))
    C.info("results added to %s" % path)


def ident_of(x):
    """The identity fields the dashboard / decode service keep for a 3G cell."""
    out = {k: x.get(k) for k in ("mcc", "mnc", "lac", "rac", "cell_id", "rnc", "cid", "barred")}
    out["operator"] = C.operator(x["mcc"], x["mnc"]) if x.get("mcc") else ""
    return out


def make_args(**kw):
    """Default options (as the command line would give them) for use from other tools."""
    ap = argparse.ArgumentParser()
    add_args(ap)
    a = ap.parse_args([])
    a.file, a.dual = None, False
    for k, v in kw.items():
        setattr(a, k, v)
    if not R.available():
        a.no_sib = True
    return a


# ------------------------------------------------------------------------------------------ main
def add_args(ap):
    ap.add_argument("--bands", nargs="+", choices=sorted(U.BAND_DL), help="3G bands (default: I VIII)")
    ap.add_argument("--uarfcn", type=int, nargs="+", help="DL UARFCNs to decode (instead of a band scan)")
    ap.add_argument("--gain", type=float, default=40.0, help="starting gain in dB (default 40; adjusted automatically)")
    ap.add_argument("--no-auto-gain", action="store_true", help="keep --gain fixed")
    ap.add_argument("--secs", type=float, default=0.08,
                    help="seconds recorded per band step (default 0.08: 70 ms after the radio's first 10 ms)")
    ap.add_argument("--sib-secs", type=float, default=1.4,
                    help="seconds recorded per carrier for the system information (default 1.4: SIB1/SIB3 are "
                         "typically repeated every 0.32-1.28 s)")
    ap.add_argument("--no-sib", action="store_true", help="only find cells (PSC, Ec/Io), no identity")
    ap.add_argument("--psch-min", type=float, default=8.0, help="P-SCH peak threshold in noise spreads above the median (default 8; noise alone reaches "
                         "~4.5)")
    ap.add_argument("--code-min", type=float, default=3.0,
                    help="scrambling code threshold, x the median (default 3; noise alone reaches ~1.7)")
    ap.add_argument("--loop", action="store_true", help="scan again and again (Ctrl-C to stop)")
    ap.add_argument("--low-if-mhz", type=float, default=0.6, help="radio tuned this far above (default 0.6)")
    ap.add_argument("--csv", default="~/field/umts_cells.csv", help="CSV file results are added to ('' = none)")
    ap.add_argument("--selftest", action="store_true", help="decode synthetic 3G cells (no radio needed)")
    ap.add_argument("--debug", action="store_true", help="show the sync peaks and code search of every carrier")
    ap.add_argument("--no-color", action="store_true", help="plain text output")


def main():
    ap = argparse.ArgumentParser(description="3G (UMTS) cell identity decoder (BladeRF).",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    add_args(ap)
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    if not args.no_sib and not R.available():
        C.warn("3G message decoder (pycrate) not found - showing cells without identity")
        args.no_sib = True
    if args.selftest:
        return selftest(args)
    import lte.decode as L
    L.clean_leftovers()
    C.be_nice()
    args.file = None
    try:
        L.RADIO[0] = L.LibRadio(False)
    except Exception as e:                                     # noqa: BLE001
        C.warn("could not keep the radio open (%s) - using bladeRF-cli" % e)
    if args.uarfcn:
        bad = [u for u in args.uarfcn if U.band_of_uarfcn(u) is None]
        if bad:
            C.warn("not a 3G downlink UARFCN: %s" % " ".join(map(str, bad)))
        bands = sorted({U.band_of_uarfcn(u) for u in args.uarfcn if U.band_of_uarfcn(u)})
    else:
        bands = args.bands or DEFAULT_BANDS
    C.stop_on_first_ctrl_c()
    t_all, cells, passes = time.time(), {}, 0
    try:
        while True:
            passes += 1
            if args.loop:
                C.heading("Pass %d   (Ctrl-C to stop)" % passes)
            this = []
            for b in bands:
                us = [u for u in (args.uarfcn or []) if U.band_of_uarfcn(u) == b] or None
                for c in scan_band(args, b, us, known=cells):
                    c["pass"] = passes
                    key = (c["uarfcn"], c["psc"])
                    if key not in cells or (c.get("ident") or {}).get("cell_id") is not None:
                        cells[key] = c
                    this.append(c)
            if args.csv and this:
                write_csv(args.csv, this)
            if not args.loop:
                break
    except KeyboardInterrupt:
        print("")
        C.warn("stopped - showing the results so far")
    finally:
        C.ignore_ctrl_c()
    summary(list(cells.values()), t_all)
    return 0


# ------------------------------------------------------------------------------------------ self-test
def synth_cell(psc, frames, sfn0, rng, mcc, mnc, lac, cid):
    sibs = R.encode_sibs(mcc=mcc, mnc=mnc, lac=lac, rac=psc % 256, cell_id=cid)
    tb = R.bch_blocks(sibs, SIB_SCHEDULE)
    return U.tx_cell(psc, frames, sfn0, tb, rng)


def selftest(args):
    """Synthetic band I recording (two carriers, three cells, one weak) and long recordings per carrier, through
    the whole decoder - frequency error, clock error, multipath and noise included."""
    rng = np.random.default_rng(7)
    cfo, ppm = 1830.0, 1.3
    cells = [  # uarfcn, psc, mcc, mnc, lac, cell id, delay (chips), power dB
        (10612, 123, "234", "15", 0x1a2b, 0x0abc123, 700.3, 0.0),
        (10612, 37, "234", "15", 0x1a2b, 0x0abc124, 9000.6, -5.0),
        (10637, 400, "234", "20", 0x0321, 0x0f00001, 20000.1, -2.0)]
    fc_scan = None
    plan = tune_plan("I")
    for fc, chans in plan:
        if 10612 in chans and 10637 in chans:
            fc_scan = fc
            break
    C.info("self-test: %d cells on UARFCN 10612 / 10637, frequency error %+.0f Hz, clock %+.1f ppm, 2-path channel"
           % (len(cells), cfo, ppm))
    cache = {}

    def gen(u, frames, sfn0):
        y = np.zeros(frames * U.FRAME * U.OS, np.complex64)
        for (uu, psc, mcc, mnc, lac, cid, delay, pdb) in cells:
            if uu != u:
                continue
            ch = synth_cell(psc, frames + 1, sfn0, rng, mcc, mnc, lac, cid)
            x = U.shape(ch)
            x = np.roll(x, int(delay * U.OS))[:len(y)]
            x = U.channel(x, rng, delay=0.37, cfo=0, snr_db=60, paths=((0, 1.0), (5, 0.4)))
            y += x * 10 ** (pdb / 20)
        return y

    def signal(kind, f):
        if kind == "scan":
            n = int(0.07 * FS_SCAN)
            out = np.zeros(n, np.complex64)
            for u in sorted({c[0] for c in cells}):
                if abs(U.uarfcn_mhz(u) * 1e6 - f) > USABLE_HALF:
                    continue
                y = gen(u, 8, 100)
                Y = np.fft.fft(y)
                m = len(Y) * 4                                       # 7.68 -> 30.72 Msps
                Z = np.zeros(m, np.complex64)
                h = len(Y) // 2
                Z[:h], Z[-h:] = Y[:h], Y[-h:]
                z = np.fft.ifft(Z) * 4
                z = U.derotate(z, -(U.uarfcn_mhz(u) * 1e6 - f), fs=FS_SCAN)
                out += z[:n]
            out = U.derotate(out, -cfo, fs=FS_SCAN)
            nz = np.sqrt(np.mean(np.abs(out) ** 2) * 0.05)
            return out + nz * (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)
        u = U.mhz_to_uarfcn(f / 1e6)
        if u not in cache:
            frames = int(args.sib_secs * 100) + 2
            y = gen(u, frames, 1000)
            cache[u] = U.channel(y, rng, cfo=cfo, snr_db=8, ppm=ppm)
        return cache[u]

    t_all = time.time()
    w = USABLE_HALF - CARRIER_HALF
    found = scan_band(args, "I", signal=signal,
                      plan=[(fc_scan, [u for u in U.band_uarfcns("I") if abs(U.uarfcn_mhz(u) * 1e6 - fc_scan) <= w])])
    summary(found, t_all)
    ok = 0
    for (u, psc, mcc, mnc, lac, cid, _d, _p) in cells:
        c = next((c for c in found if c["uarfcn"] == u and c["psc"] == psc), None)
        x = (c or {}).get("ident") or {}
        good = c is not None and (args.no_sib or (x.get("cell_id") == cid and x.get("lac") == lac
                                                  and x.get("mcc") == mcc and x.get("mnc") == mnc))
        ok += good
        print("  %s UARFCN %d PSC %d%s" % (C.c("PASS", "green") if good else C.c("FAIL", "red"), u, psc,
                                          "" if c else " (not found)"))
    extra = [c for c in found if (c["uarfcn"], c["psc"]) not in {(x[0], x[1]) for x in cells}]
    for c in extra:
        print("  %s UARFCN %d PSC %d found but not transmitted" % (C.c("FAIL", "red"), c["uarfcn"], c["psc"]))
    good = ok == len(cells) and not extra
    print(C.c("self-test %s" % ("passed" if good else "FAILED"), "green" if good else "red"))
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())

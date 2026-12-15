#!/usr/bin/env python3
"""Every MIB of every cell on one LTE carrier, each with its exact time.

  python3 lte/mib_stream.py --earfcn 1363                 # all PCIs on EARFCN 1363, 1 s recording
  python3 lte/mib_stream.py --earfcn 1363 --secs 2 --loop # 2 s recordings, again and again (Ctrl-C to stop)
  python3 lte/mib_stream.py --earfcn 1363 --dual          # both antennas, combined per cell
  python3 lte/mib_stream.py --earfcn 1363 --pci 21 199    # only these PCIs (each searched for specifically,
                                                          # also when too weak for the blind search)

A cell sends its MIB (PBCH) in subframe 0 of every 10 ms radio frame. For each recording:
  1. every cell on the carrier is found and identified with lte/decode.py's decoder (cell search, weak-cell
     search, other sectors of each mast, interference cancellation; Cell ID from SIB1);
  2. each cell's signal is lined up on its own frame timing and the MIB of EVERY frame is demodulated on its own
     (srsRAN's PBCH decoder via the mib_stream helper; frames are not combined), so each line is one MIB that was
     actually received;
  3. each MIB gets its time: the moment the recording started + the sample position of that frame's subframe 0.
Timing: between MIBs, and between cells, exact to one sample (65 ns at 15.36 Msps). The absolute time comes from
the Pi's clock at the moment the recording's last sample arrived, minus the recording's length (so the radio's
start-up time does not count): about a millisecond plus the Pi clock's own error (NTP: check `timedatectl`
says "System clock synchronized: yes"). With --loop each recording is checked against the cell's own frame count
("timing check" line). The recordings are not continuous (the gaps are the processing time).

Output: one line per MIB (time to the microsecond, PCI, SFN, MIB bytes), the frame timing of each cell relative to
the first, ~/field/lte_mib_stream.csv, and every MIB in ~/field/pcap/lte_mib_<time>.pcapng with its exact time.
Run with LD_LIBRARY_PATH=/usr/local/lib.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", str(max(1, (os.cpu_count() or 4) - 1)))
os.environ.setdefault("OMP_NUM_THREADS", os.environ["OPENBLAS_NUM_THREADS"])
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 lte/mib_stream.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
import lte.decode as L                               # noqa: E402
import core.pcap as pcap_out                                      # noqa: E402

CSV = os.path.expanduser("~/field/lte_mib_stream.csv")


def helper():
    path = L.pdsch_ue().parent / "mib_stream"
    if not path.is_file():
        sys.exit("The mib_stream helper is not built (%s).\nRe-run the srsRAN patch and build it:\n"
                 "  python3 ~/fbs-upload/native/srsran/print_sib1.py && cd ~/srsRAN_4G/build && "
                 "cmake .. && make -j3 mib_stream" % path)
    return str(path)


def decoder_args(args):
    """The settings lte/decode.py's decoder expects (its own defaults), plus this tool's."""
    return argparse.Namespace(
        gain=args.gain, gain_now=args.gain, gain_now2=args.gain, no_auto_gain=False, secs=args.secs, dual=args.dual,
        low_if_mhz=0.6, file=None, file_rate=None, search_secs=0.08, no_weak_search=False, pss_min=None,
        no_siblings=False, show_failed_siblings=False, only=bool(args.pci), no_cancel=False, retries=0,
        srsran_timeout=30, srsran_log=None, debug_search=False, always_decode=False, full_every=10, csv="",
        targets={args.earfcn: list(args.pci)} if args.pci else {}, _targets_now=list(args.pci or []),
        _earfcn_now=args.earfcn, _done_pcis=set(), loop=False)


def cell_signal(x1, x2, rate, cell):
    """The cell's signal from its subframe 0 on, frequency offset removed, both antennas combined, at its own
    standard rate -> (complex64 array, rate)."""
    off = float(cell.get("offset") or 0.0)
    if x2 is not None:
        w1, w2, _share = L.cell_weights(x1, x2, rate, cell["pci"], off)
        x = (w1 * x1 + w2 * x2).astype(np.complex64)
    else:
        x = x1
    sig = L.derotate(x, off, rate)[int(cell["start"]):]
    native = L.NATIVE_RATE.get(cell.get("mib") or 0, rate)
    k = rate / native
    if k > 1.01 and abs(k - round(k)) < 1e-6:
        from scipy.signal import resample_poly
        sig = resample_poly(sig, 1, int(round(k))).astype(np.complex64)
        return sig, native
    return sig.astype(np.complex64), rate


def without_others(x1, x2, rate, cell, cells):
    """The recording with every OTHER cell removed (interference cancellation, lte/cancel.py: their reference
    signals, sync signals and MIB channel rebuilt and subtracted, strongest first), so a cell under a stronger one
    gets its MIBs read without it."""
    from lte.cancel import cancel_crs
    own_rb = {7680000: 25, 15360000: 50, 23040000: 75, 30720000: 100}.get(int(round(rate)), 50)
    others = sorted([o for o in cells if o is not cell], key=lambda o: -(o.get("strength") or 0))
    for o in others:
        kw = dict(rate=rate, start=int(o["start"]), pci=o["pci"], n_rb=min(o.get("mib") or own_rb, own_rb),
                  ports=o.get("ports") or 2, cfo_hz=float(o.get("offset") or 0.0), mib_hex=o.get("mib_hex"))
        x1 = cancel_crs(x1, **kw)
        if x2 is not None:
            x2 = cancel_crs(x2, **kw)
    return x1, x2


def stream_cell(sig, rate, cell):
    """MIB of every frame -> [(frame index, sfn or None, hex, snr)]."""
    nframes = len(sig) // int(round(rate / 100))
    fh = tempfile.NamedTemporaryFile(prefix="mib_", suffix=".cf32", delete=False, dir="/dev/shm")
    fh.write(sig.tobytes())
    fh.close()
    try:
        out = subprocess.run([helper(), fh.name, str(cell["pci"]), str(cell["mib"]), str(cell.get("ports") or 2),
                              str(nframes)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120,
                             preexec_fn=L._srsran_child).stdout.decode(errors="replace")
    finally:
        os.unlink(fh.name)
    rows = []
    for line in out.splitlines():
        p = dict(kv.split("=", 1) for kv in line.split()[2:] if "=" in kv)
        if not line.startswith("FRAME"):
            continue
        k = int(line.split()[1])
        if p.get("found") == "1":
            rows.append((k, int(p["sfn"]), p["hex"], float(p.get("snr", "nan"))))
        else:
            rows.append((k, None, None, float(p.get("snr", "nan"))))
    return rows


def rescue(x1, x2, rate, cell, got):
    """Most MIBs failed although the cell was found: usually the frame timing is half a frame (5 ms) out - the sync
    signal repeats every 5 ms and only the MIB is in subframe 0 - or the radio's frequency has drifted since the
    cell's offset was measured (it moves while the radio warms up). Each is tried on the first 0.3 s, and the MIB's
    own check (CRC) decides. Returns the better {start, offset} or None."""
    half = int(round(rate * 0.005))
    n = int(rate * 0.3)
    off0 = float(cell.get("offset") or 0.0)
    best, best_score = None, got
    for dstart in (0, half, -half):
        st = int(cell["start"]) + dstart
        if st < 0 or st + n > len(x1):
            continue
        for doff in (0, 150, -150, 300, -300, 500, -500, 800, -800):
            if dstart == 0 and doff == 0:
                continue
            trial = dict(cell, start=st, offset=off0 + doff)
            sl = slice(0, st + n)
            sig, crate = cell_signal(x1[sl], None if x2 is None else x2[sl], rate, trial)
            rows = stream_cell(sig, crate, trial)
            score = sum(1 for r in rows if r[1] is not None) / max(1, len(rows))
            if score > best_score + 0.1:
                best, best_score = {"start": st, "offset": off0 + doff}, score
            if best_score >= 0.9:
                return best
    return best


def clock_check(args, all_rows):
    """The cell's frames are exactly 10 ms apart and numbered (SFN, 0..1023), so between two recordings the number
    of frames that really passed is known exactly; the Pi clock's timestamps should agree. The difference is how
    much the timestamps of the two recordings disagree (radio latency + Pi clock drift)."""
    ok = [r for r in all_rows if r[3] is not None]
    if not ok:
        return
    t, c, _k, sfn = ok[0][:4]
    prev = args._clock.get(c["pci"])
    args._clock[c["pci"]] = (t, sfn)
    if prev is None:
        return
    elapsed = t - prev[0]
    frames = (sfn - prev[1]) % 1024
    frames += 1024 * int(round((elapsed / 0.010 - frames) / 1024.0))
    err = elapsed - frames * 0.010
    C.info("  timing check (PCI %d): %.2f s since the last recording by the cell's own frame count; the Pi clock's "
           "timestamps differ from that by %+.3f ms" % (c["pci"], frames * 0.010, err * 1e3))


def utc_us(t):
    return time.strftime("%H:%M:%S", time.gmtime(t)) + ".%06d" % int(round((t % 1) * 1e6) % 1000000)


def one_recording(args, dargs, freq_mhz, pcap, csvfh, n_rec):
    rate = 15.36e6
    known = L.carrier_memory().get(str(args.earfcn), {})
    if known.get("width"):
        rate = L.carrier_rate(known["width"])
    if known.get("gain") is not None:
        dargs.gain_now = float(known["gain"])
        dargs.gain_now2 = float(known.get("gain2", known["gain"]))
    L.SHOW_LEVELS[0] = args.verbose
    x1, x2 = L.auto_gain(dargs, freq_mhz, rate, *L.record(dargs, freq_mhz, rate))
    L.SHOW_LEVELS[0] = True
    if x1 is None:
        C.warn("recording failed")
        return 0
    t0 = getattr(dargs, "_capture_t", time.time())     # when the first sample was on air (Pi clock)
    # identify the cells on the first 0.5 s only (enough to find them, their timing and identity; the heavy
    # searching and interference cancellation then take a quarter of the time); every MIB is read from all of it
    n_id = min(len(x1), int(rate * 0.5))
    known = args._known                                  # cells identified in earlier recordings (pci -> cell)
    cells = []
    if known and (n_rec - 1) % args.full_every:
        # quick path: the cells are known (width, antennas, identity) - only their frame timing is needed, from
        # their sync signals (reliable even when a single MIB would not decode); no full decode
        C.status("  recording %d: finding the frame timing of %s..." % (n_rec, ", ".join("PCI %d" % p for p in known)))
        for pci, k in known.items():
            start = None
            for x in ([x1] if x2 is None else [x1, x2]):
                al = L.align_wide(x[:n_id], rate, pci, float(k.get("offset") or 0.0))
                if al is not None:
                    start = n_id - len(al)
                    break
            if start is not None:
                cells.append(dict(k, start=start))
        C.clear_status()
    if not cells:
        C.status("  recording %d: finding the cells and where their frames start..." % n_rec)
        import contextlib
        import io
        quiet = io.StringIO()
        with (contextlib.nullcontext() if args.verbose else contextlib.redirect_stdout(quiet)):
            found = L._decode_capture(dargs, freq_mhz, rate, x1[:n_id], None if x2 is None else x2[:n_id])
        C.clear_status()
        cells = [c for c in found if (c.get("mib") or c.get("ident")) and c.get("start") is not None]
        missed = [c for c in found if c not in cells and c.get("pci") is not None]
        if missed and not args.verbose:
            C.info("  also heard but no MIB: %s" % ", ".join("PCI %d" % c["pci"] for c in missed))
        for c in cells:
            old = known.get(c["pci"], {})
            known[c["pci"]] = {"pci": c["pci"], "mib": c.get("mib") or old.get("mib"),
                               "ports": c.get("ports") or old.get("ports"), "ident": c.get("ident") or old.get("ident"),
                               "offset": c.get("offset"), "mib_hex": c.get("mib_hex"), "strength": c.get("strength")}
    if args.pci:
        cells = [c for c in cells if c["pci"] in args.pci]
    if not cells:
        C.warn("recording %d: no cell whose MIB decodes on EARFCN %d (signal too weak this time)" % (n_rec, args.earfcn))
        return 0
    for c in cells:
        if not c.get("mib"):
            c["mib"] = known.get("width") or 50
        L.remember_carrier(args.earfcn, c["mib"], dargs.gain_now, dargs.gain_now2 if args.dual else None)
    C.heading("Recording %d   %s UTC   %.2f s   %d cell%s" % (n_rec, utc_us(t0), len(x1) / rate, len(cells),
                                                            "" if len(cells) == 1 else "s"))
    ref = min(cells, key=lambda c: c["start"])
    all_rows, stats = [], []
    for c in sorted(cells, key=lambda c: c["pci"]):
        C.status("  PCI %d: demodulating every MIB (checking frame timing and frequency if they fail)..." % c["pci"])
        sig, crate = cell_signal(x1, x2, rate, c)
        rows = stream_cell(sig, crate, c)
        n_ok = sum(1 for r in rows if r[1] is not None)
        if rows and n_ok < 0.5 * len(rows):
            better = rescue(x1, x2, rate, c, n_ok / len(rows))
            if better:
                c.update(better)
                if c["pci"] in known:
                    known[c["pci"]]["offset"] = c["offset"]
                sig, crate = cell_signal(x1, x2, rate, c)
                rows2 = stream_cell(sig, crate, c)
                if sum(1 for r in rows2 if r[1] is not None) > n_ok:
                    rows = rows2
                    n_ok = sum(1 for r in rows if r[1] is not None)
        if len(cells) > 1 and not args.no_cancel and rows and n_ok < 0.9 * len(rows):
            # MIBs missed: read them again with the other cells removed, keep whichever got more
            C.status("  PCI %d: %d of %d MIBs - again with the other %d cell%s removed..." % (
                c["pci"], n_ok, len(rows), len(cells) - 1, "" if len(cells) == 2 else "s"))
            y1, y2 = without_others(x1, x2, rate, c, cells)
            sig, crate = cell_signal(y1, y2, rate, c)
            rows2 = stream_cell(sig, crate, c)
            if sum(1 for r in rows2 if r[1] is not None) > n_ok:
                rows = rows2
        C.clear_status()
        x = c.get("ident") or {}
        label = "PCI %d%s" % (c["pci"], (" (Cell ID %d, %s)" % (x["cell_id"], x.get("operator") or "?")) if x else "")
        frame_s = (c["start"] - ref["start"]) / rate % 0.010
        ok = [r for r in rows if r[1] is not None]
        stats.append((c["pci"], label, len(ok), len(rows), frame_s, np.nanmean([r[3] for r in rows]) if rows else
                      float("nan")))
        for k, sfn, hx, snr in rows:
            t = t0 + c["start"] / rate + k * 0.010
            all_rows.append((t, c, k, sfn, hx, snr, label))
    all_rows.sort(key=lambda r: r[0])
    for t, c, k, sfn, hx, snr, label in all_rows:
        if sfn is None:
            if args.show_missed:
                print(C.c("  %s  PCI %-3d  frame %3d  no MIB (SNR %.1f dB)" % (utc_us(t), c["pci"], k, snr), "grey"))
            continue
        if not args.quiet:
            print("  %s  PCI %-3d  SFN %4d  MIB %s  SNR %5.1f dB" % (utc_us(t), c["pci"], sfn, hx, snr))
        if pcap is not None:
            pcap.lte_rrc(pcap_out.LTE_RRC_BCCH_BCH, bytes.fromhex(hx), earfcn=args.earfcn, pci=c["pci"], ts=t,
                         sfn=sfn, note="frame %d of the recording" % k)
        if csvfh is not None:
            csvfh.write("%s,%.6f,%d,%d,%d,%s,%.1f,%d\n" % (time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) +
                                                          ".%06d" % int(round((t % 1) * 1e6) % 1000000), t,
                                                          args.earfcn, c["pci"], sfn, hx, snr, n_rec))
    if pcap is not None:
        pcap.flush()
    if csvfh is not None:
        csvfh.flush()
    t = C.Table(["PCI", "Cell", "MIBs decoded", "Frame timing vs first cell", "Average SNR"],
                align={"PCI": "right", "MIBs decoded": "right", "Frame timing vs first cell": "right",
                       "Average SNR": "right"})
    for pci, label, ok, n, frame_s, snr in stats:
        t.add([pci, label.split(" ", 2)[2] if "(" in label else "-",
               ("%d of %d frames" % (ok, n), "green" if ok == n else ("yellow" if ok else "red")),
               "%+.3f us" % (frame_s * 1e6 if frame_s < 0.005 else (frame_s - 0.010) * 1e6), "%.1f dB" % snr])
    t.show("EARFCN %d: MIBs per cell (every frame demodulated on its own)" % args.earfcn)
    clock_check(args, all_rows)
    return sum(s[2] for s in stats)


def main():
    ap = argparse.ArgumentParser(description="Every MIB of every cell on one LTE carrier, with exact times.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--earfcn", type=int, required=True, help="the LTE carrier (EARFCN)")
    ap.add_argument("--pci", type=int, nargs="+", help="only these PCIs (default: every cell found)")
    ap.add_argument("--secs", type=float, default=1.0, help="seconds per recording (default 1 = 100 MIBs per cell)")
    ap.add_argument("--loop", action="store_true", help="record again and again (Ctrl-C to stop)")
    ap.add_argument("--dual", action="store_true", help="use both antennas, combined per cell")
    ap.add_argument("--gain", type=float, default=20.0, help="starting gain (adjusted automatically)")
    ap.add_argument("--quiet", action="store_true", help="no line per MIB, only the table per recording")
    ap.add_argument("--no-cancel", action="store_true",
                    help="read each cell's MIBs without first removing the other cells (faster, fewer MIBs)")
    ap.add_argument("--show-missed", action="store_true", help="also a line for frames whose MIB did not decode")
    ap.add_argument("--full-every", type=int, default=5,
                    help="--loop: full search for new cells every N recordings (default 5); in between only the "
                         "known cells' frame timing is found again (quicker, works on weaker recordings)")
    ap.add_argument("--verbose", action="store_true",
                    help="show the cell finding step in full (the normal decoder's output) and the recording levels")
    pcap_out.add_args(ap)
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    helper()
    freq_mhz = L.earfcn_to_mhz(args.earfcn)
    if freq_mhz is None:
        sys.exit("EARFCN %d is not an LTE downlink channel" % args.earfcn)
    L.clean_leftovers()
    C.be_nice()
    import lte.fastsync as lte_fastsync
    lte_fastsync.install()
    try:
        L.RADIO[0] = L.LibRadio(args.dual)
    except Exception as e:
        C.warn("could not keep the radio open (%s) - using bladeRF-cli" % e)
    dargs = decoder_args(args)
    args._known = {}
    args._clock = {}
    pcap = pcap_out.open_from_args(args, "lte_mib_%d" % args.earfcn)
    os.makedirs(os.path.dirname(CSV), exist_ok=True)
    new = not os.path.exists(CSV)
    csvfh = open(CSV, "a")
    if new:
        csvfh.write("utc,unix_time,earfcn,pci,sfn,mib_hex,snr_db,recording\n")
    C.info("EARFCN %d (%.1f MHz): every MIB of every cell, timed from the recording start (Pi clock) + sample position"
           % (args.earfcn, freq_mhz))
    C.stop_on_first_ctrl_c()
    n_rec, total = 0, 0
    try:
        while True:
            n_rec += 1
            total += one_recording(args, dargs, freq_mhz, pcap, csvfh, n_rec)
            if not args.loop:
                break
    except KeyboardInterrupt:
        print("")
        C.warn("stopped")
    finally:
        C.ignore_ctrl_c()
        csvfh.close()
    C.info("%d MIBs in %d recording%s; added to %s" % (total, n_rec, "" if n_rec == 1 else "s", CSV))
    pcap_out.report(pcap)
    return 0


if __name__ == "__main__":
    sys.exit(main())

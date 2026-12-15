#!/usr/bin/env python3
"""GSM cell scanner and tracker for the BladeRF (gr-gsm decoder).

  Scan a whole band (finds every cell and its identity):
      python3 gsm/scan.py --band 900
      python3 gsm/scan.py --band 1800
  Scan chosen channels:
      python3 gsm/scan.py --arfcn 1 6 13 22 114 116 119
  Track one channel continuously (prints every cell-ID broadcast, statistics on exit):
      python3 gsm/scan.py --arfcn 13

Run with LD_LIBRARY_PATH=/usr/local/lib (libbladeRF). Stop with Ctrl-C at any time; the summary table is
always printed. The cell identity comes from System Information type 3, which a cell broadcasts every
0.94 s, so tracking can report a cell at most about once a second.
"""
import argparse
import os
import signal
import struct
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 gsm/scan.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                     # noqa: E402
import core.pcap as pcap_out                        # noqa: E402
import pmt                             # noqa: E402
from gnuradio import blocks, gr, gsm   # noqa: E402
import osmosdr                         # noqa: E402

SAMPLE_RATE = 2e6
SI3_PERIOD = 4 * 51 * 120.0 / 26.0 / 1000.0          # one SI3 every 4 x 51-multiframes = 0.9415 s
BANDS = {
    "900": list(range(1, 125)) + list(range(975, 1024)),      # P-GSM 935.2-959.8 MHz, then E-GSM 925.2-934.8
    "1800": list(range(512, 886)),                              # DCS 1800: 1805.2-1879.8 MHz
}
BANDS["all"] = BANDS["900"] + BANDS["1800"]


# ------------------------------------------------------------------------------- other radio users
def _ancestors():
    """This process and its parents (timeout, shell, sudo...): never stopped by stop_other_scanners()."""
    keep, pid = set(), os.getpid()
    while pid > 1 and pid not in keep:
        keep.add(pid)
        try:
            with open("/proc/%d/stat" % pid) as fh:
                pid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    return keep


def stop_other_scanners():
    """Stop any other GSM tool still holding the BladeRF (e.g. left running in another terminal)."""
    keep, pids = _ancestors(), []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) in keep:
            continue
        try:
            cmd = open("/proc/%s/cmdline" % name, "rb").read().replace(b"\x00", b" ").decode(errors="replace")
        except OSError:
            continue
        if "python" in cmd and any(t in cmd for t in ("gsm/scan.py", "gsm/dual.py", "gsm/neighbours.py", "gsm.scan", "gsm.dual",
                                                       "gsm.neighbours", "grgsm_scanner")):
            pids.append(int(name))
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    if pids:
        time.sleep(1.5)
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    return pids


# ---------------------------------------------------------------------------------- message parsing
def _to_bytes(obj):
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj)
    if isinstance(obj, tuple):
        for part in obj:
            got = _to_bytes(part)
            if got and len(got) >= 12:
                return got
    if isinstance(obj, list) and obj and isinstance(obj[0], int):
        try:
            return bytes(bytearray(obj))
        except ValueError:
            return None
    return None


def blob_of(msg):
    """Raw bytes (GSMTAP header + L2 frame) of a gr-gsm decoder message."""
    candidates = []
    for getter in (lambda: pmt.to_python(msg), lambda: pmt.to_python(pmt.cdr(msg)),
                   lambda: pmt.blob_data(pmt.cdr(msg))):
        try:
            candidates.append(getter())
        except Exception:
            pass
    for obj in candidates:
        if obj is None:
            continue
        try:
            raw = bytes(bytearray(obj))
            if len(raw) >= 12:
                return raw
        except (TypeError, ValueError):
            pass
        raw = _to_bytes(obj)
        if raw and len(raw) >= 12:
            return raw
    return None


def _si3_body(raw):
    """The SI3 message (RR type 0x1b) inside a decoded frame, or None."""
    if not raw:
        return None
    starts = []
    if len(raw) > 1 and 1 <= raw[1] <= 12:
        starts.append(raw[1] * 4)                      # GSMTAP header length in 32-bit words
    starts.extend((16, 0))
    for off in starts:
        if off + 12 <= len(raw) and raw[off + 2] == 0x1b:
            return raw[off:]
    return None


def si3_cell(raw, arfcn, freq):
    """Cell identity from an SI3 frame -> dict(arfcn, mhz, cid, lac, mcc, mnc, operator, power) or None."""
    body = _si3_body(raw)
    if body is None:
        return None
    cid = (body[3] << 8) + body[4]
    if cid == 0:
        return None
    mcc = (body[5] & 0xF) * 100 + ((body[5] & 0xF0) >> 4) * 10 + (body[6] & 0xF)
    mnc = (body[7] & 0xF) * 10 + (body[7] >> 4)
    if ((body[6] & 0xF0) >> 4) < 10:                   # 3-digit MNC
        mnc = mnc * 10 + ((body[6] & 0xF0) >> 4)
    lac = (body[8] << 8) + body[9]
    try:
        power = struct.unpack_from("b", raw, 6)[0]      # GSMTAP signal level
    except struct.error:
        power = None
    return {"arfcn": arfcn, "mhz": freq / 1e6, "cid": cid, "lac": lac, "mcc": mcc, "mnc": mnc,
            "operator": C.operator(mcc, mnc), "power": power}


def cell_line(cell, gap=None):
    """One coloured console line for a decoded cell."""
    op = cell["operator"] or "?"
    return "%s  %s  ARFCN %4d  %7.1f MHz  %s  LAC %5d  %s  power %4s" % (
        C.c(C.now_stamp(), "grey"), C.c("%5.1fs" % gap, "grey") if gap is not None else "      ",
        cell["arfcn"], cell["mhz"], C.c("Cell ID %5d" % cell["cid"], "green+bold"), cell["lac"],
        C.c("%-9s %03d-%02d" % (op, cell["mcc"], cell["mnc"]), C.OPERATOR_COLOUR.get(op, "")),
        cell["power"] if cell["power"] is not None else "-")


# ----------------------------------------------------------------------------------------- receiver
SDR_ARGS = "bladerf=%s" % (C.blade_serial() or "0")      # FBS_BLADE: this tool's blade by serial
if os.environ.get("SDR", "").strip().lower() in ("lime", "limesdr"):     # SDR=lime: LimeSDR instead of BladeRF
    import sdr.lime as sdr_lime
    SDR_ARGS = sdr_lime.osmosdr_args()

class Receiver(gr.top_block):
    """BladeRF RX1 -> gr-gsm receiver -> BCCH/CCCH decoder, on one channel."""

    def __init__(self, freq, gain=20.0, agc=False, bandwidth=None):
        gr.top_block.__init__(self, "gsm_receiver")
        self.src = osmosdr.source(args=SDR_ARGS)
        if not SDR_ARGS.startswith("bladerf="):   # LimeSDR: RX1_L below 2 GHz, RX1_H above
            import sdr.lime as sdr_lime
            self.src.set_antenna(sdr_lime.antenna_for(freq), 0)
        self.src.set_sample_rate(SAMPLE_RATE)
        self.src.set_center_freq(freq, 0)
        self.src.set_freq_corr(0, 0)
        self.src.set_gain_mode(bool(agc), 0)
        if not agc:
            self.src.set_gain(gain, 0)
        self.src.set_bandwidth(bandwidth or SAMPLE_RATE, 0)
        self.gsm_input = gsm.gsm_input(ppm=0, osr=4, fc=freq, samp_rate_in=SAMPLE_RATE)
        self.receiver = gsm.receiver(4, ([0]), ([]))
        self.clock = gsm.clock_offset_control(freq, SAMPLE_RATE, osr=4)
        self.demapper = gsm.gsm_bcch_ccch_demapper(0)
        self.decoder = gsm.control_channels_decoder()
        self.dbg = blocks.message_debug()
        self.sync = blocks.message_debug()       # receiver emits C0 bursts only once locked (FCCH + SCH)
        self.connect((self.src, 0), (self.gsm_input, 0))
        self.connect((self.gsm_input, 0), (self.receiver, 0))
        self.msg_connect(self.clock, "ctrl", self.gsm_input, "ctrl_in")
        self.msg_connect(self.receiver, "C0", self.demapper, "bursts")
        self.msg_connect(self.receiver, "measurements", self.clock, "measurements")
        self.msg_connect(self.demapper, "bursts", self.decoder, "bursts")
        self.msg_connect(self.decoder, "msgs", self.dbg, "store")
        self.msg_connect(self.receiver, "C0", self.sync, "store")

    def synced(self):
        try:
            return self.sync.num_messages() > 0
        except Exception:
            return True


class Radio(object):
    """Opens a fresh Receiver per channel. The previous (stopped) flowgraph is kept until the new one is
    running, so gr-osmosdr re-uses the open BladeRF instead of closing and reopening it (~0.3 s vs ~2.8 s).
    A fresh decoder per channel matters: a decoder kept across many empty channels drifts in frequency and
    then misses even strong cells."""

    def __init__(self, args):
        self.args = args
        self.rx = None
        self._old = None

    def tune(self, freq):
        self.stop()
        self.n = getattr(self, "n", 0) + 1
        if self.n % 100 == 0:                    # GNU Radio does not free old flowgraphs fully: recycle
            self.close()
        try:
            with C.quiet():
                rx = Receiver(freq, self.args.gain, self.args.agc, self.args.bw)
                rx.start()
        except Exception:                        # e.g. MemoryError after hundreds of channels: start afresh
            self.close()
            time.sleep(1)
            with C.quiet():
                rx = Receiver(freq, self.args.gain, self.args.agc, self.args.bw)
                rx.start()
        self._old = self.rx
        self.rx = rx
        with C.quiet():
            self._old = None
        return rx

    def stop(self):
        if self.rx is not None:
            with C.quiet():
                try:
                    self.rx.stop()
                    self.rx.wait()
                except Exception:
                    pass

    def close(self):
        self.stop()
        with C.quiet():
            self.rx = None
            self._old = None
        import gc
        gc.collect()


def decode_samples(x, fs, freq, arfcn):
    """The same gr-gsm decoder chain as Receiver, fed from samples that were already recorded (by
    dashboard/decode_service.py, which shares one blade between 2G, 4G and 5G cells) instead of from the radio.
    x: complex baseband with the carrier at 0 Hz, fs: its sample rate, freq: the carrier (Hz).
    -> {"synced": bool, "messages": n, "cell": si3_cell dict or None}."""
    import numpy as np
    folder = "/dev/shm" if os.path.isdir("/dev/shm") else None
    fd, path = tempfile.mkstemp(suffix=".cfile", dir=folder)
    os.close(fd)
    try:
        np.asarray(x, dtype=np.complex64).tofile(path)
        with C.quiet():
            tb = gr.top_block("gsm_offline")
            src = blocks.file_source(gr.sizeof_gr_complex, path, False)
            gin = gsm.gsm_input(ppm=0, osr=4, fc=freq, samp_rate_in=fs)
            rx = gsm.receiver(4, ([0]), ([]))
            clock = gsm.clock_offset_control(freq, fs, osr=4)
            demapper = gsm.gsm_bcch_ccch_demapper(0)
            decoder = gsm.control_channels_decoder()
            dbg = blocks.message_debug()
            sync = blocks.message_debug()
            tb.connect((src, 0), (gin, 0))
            tb.connect((gin, 0), (rx, 0))
            tb.msg_connect(clock, "ctrl", gin, "ctrl_in")
            tb.msg_connect(rx, "C0", demapper, "bursts")
            tb.msg_connect(rx, "measurements", clock, "measurements")
            tb.msg_connect(demapper, "bursts", decoder, "bursts")
            tb.msg_connect(decoder, "msgs", dbg, "store")
            tb.msg_connect(rx, "C0", sync, "store")
            tb.run()
        n = dbg.num_messages()
        cell = None
        for i in range(n):
            m = dbg.get_message(i)
            raw = blob_of(m)
            if PCAP[0] is not None:
                PCAP[0].gsm(raw)
            got = si3_cell(raw, arfcn, freq)
            if got and cell is None:
                cell = got
        try:
            synced = sync.num_messages() > 0
        except Exception:
            synced = n > 0
        return {"synced": synced, "messages": n, "cell": cell}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def downlink(arfcn):
    freq = gsm.arfcn.arfcn2downlink(arfcn)
    return freq if freq and freq > 100e6 else None


PCAP = [None]            # pcap_out.PcapWriter for every decoded message, or None


def new_messages(rx, seen):
    try:
        n = rx.dbg.num_messages()
    except Exception:
        return seen, []
    out = [rx.dbg.get_message(i) for i in range(seen, n)]
    if PCAP[0] is not None:
        for m in out:
            PCAP[0].gsm(blob_of(m))
    return n, out


# --------------------------------------------------------------------------------------------- scan
def scan(args, channels):
    radio = Radio(args)
    found = {}                     # arfcn -> best cell dict (+ "seen" count)
    nosync = cellless = 0
    passes = 0
    t_all = time.time()
    C.info("Scanning %d channel(s), gain %s, up to %.1f s per channel (%.1f s if no GSM sync). Ctrl-C to stop."
           % (len(channels), "AGC" if args.agc else "%g" % args.gain, args.dwell, args.sync_secs))
    try:
        while args.passes == 0 or passes < args.passes:
            passes += 1
            t_pass = time.time()
            seen_this_pass = {}            # arfcn -> cell found on THIS pass, appended live so the dashboard fills
            for i, arfcn in enumerate(channels, 1):
                freq = downlink(arfcn)
                if freq is None:
                    continue
                C.status("  pass %d: checking ARFCN %d (%.1f MHz) started %s   channel %d of %d   %d cell(s) so far"
                         % (passes, arfcn, freq / 1e6, time.strftime("%H:%M:%S"), i, len(channels), len(found)))
                rx = radio.tune(freq)
                t0, seen, cell, synced = time.time(), 0, None, False
                while time.time() - t0 < args.dwell:
                    synced = synced or rx.synced()
                    if not synced and time.time() - t0 > args.sync_secs:
                        break
                    seen, msgs = new_messages(rx, seen)
                    for m in msgs:
                        cell = si3_cell(blob_of(m), arfcn, freq)
                        if cell:
                            break
                    if cell:
                        break
                    time.sleep(0.02)
                took = time.time() - t0
                if cell or synced or args.verbose:
                    C.clear_status()
                if cell:
                    print("%s   (%.1fs)" % (cell_line(cell), took), flush=True)
                    if getattr(args, "timing", False):
                        C.info("  timing: ARFCN %d decode %.0f ms -> Cell ID %s" % (arfcn, took * 1e3, cell["cid"]))
                    prev = found.get(arfcn)
                    cell["seen"] = (prev["seen"] + 1) if prev else 1
                    cell["pass"] = passes
                    found[arfcn] = cell
                    seen_this_pass[arfcn] = cell
                elif synced:
                    cellless += 1
                    print("%s          ARFCN %4d  %7.1f MHz  %s   (%.1fs)" % (
                        C.c(C.now_stamp(), "grey"), arfcn, freq / 1e6, C.c("GSM signal, no cell ID decoded",
                                                                            "yellow"), took), flush=True)
                elif args.verbose:
                    nosync += 1
                    print("%s          ARFCN %4d  %7.1f MHz  %s" % (C.c(C.now_stamp(), "grey"), arfcn, freq / 1e6,
                                                                    C.c("no GSM signal", "grey")), flush=True)
                else:
                    nosync += 1
            if args.csv and seen_this_pass:
                # append what this pass saw now, so the live dashboard's 2G table fills during the scan (in
                # --passes 0 the loop never ends, so a single write at the end would never run)
                write_scan_csv(args.csv, seen_this_pass)
            C.info("pass %d finished in %.0f s - %d cell(s) so far" % (passes, time.time() - t_pass, len(found)))
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    except Exception as e:                       # never lose what was found
        C.clear_status()
        C.warn("scan stopped by an error (%s) - showing what was found" % e)
    finally:
        C.ignore_ctrl_c()
        try:
            radio.close()
        except Exception:
            pass
    t = C.Table(["ARFCN", "MHz", "Operator", "MCC-MNC", "LAC", "Cell ID", "Power", "Seen"],
                align={"ARFCN": "right", "MHz": "right", "LAC": "right", "Cell ID": "right", "Power": "right",
                       "Seen": "right"})
    order = sorted(found, key=lambda a: (BANDS["1800"].count(a) > 0, a < 900, a))
    for a in order:
        x = found[a]
        t.add([a, "%.1f" % x["mhz"], C.op_cell(x["operator"]), "%03d-%02d" % (x["mcc"], x["mnc"]), x["lac"],
               (x["cid"], "green+bold"), x["power"] if x["power"] is not None else "-",
               "%d/%d" % (x["seen"], passes)])
    if not getattr(args, "child", False):            # a chunk worker: the parent prints the merged table
        t.show("GSM cells found: %d   (%d pass(es), %.0f s)" % (len(found), passes, time.time() - t_all))
    # the CSV is written per pass in the loop above (so the live dashboard fills and --passes 0 still records),
    # so nothing to write here
    return 0


def write_scan_csv(path, found):
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a") as fh:
        if new:
            fh.write("utc,arfcn,mhz,operator,mcc,mnc,lac,cell_id,power,pass\n")
        for a, x in sorted(found.items()):
            fh.write("%s,%d,%.1f,%s,%d,%d,%d,%d,%s,%s\n" % (C.utc_iso(), a, x["mhz"], x["operator"], x["mcc"],
                                                            x["mnc"], x["lac"], x["cid"], x["power"],
                                                            x.get("pass", "")))
    C.info("results added to %s" % path)


# -------------------------------------------------------------------------------------------- track
class TrackStats(object):
    """Decode-rate bookkeeping for single-channel tracking."""

    def __init__(self):
        self.t_start = time.time()
        self.t_first = self.t_last = None
        self.decoded = self.missed = self.restarts = 0
        self.longest = 0.0
        self.cells = {}            # cid -> cell dict
        self.power = []

    def add(self, cell):
        now = time.time()
        gap = None
        if self.t_last is None:
            self.t_first = now
        else:
            gap = now - self.t_last
            self.longest = max(self.longest, gap)
            self.missed += max(0, int(round(gap / SI3_PERIOD)) - 1)
        self.t_last = now
        self.decoded += 1
        self.cells[cell["cid"]] = cell
        if cell["power"] is not None:
            self.power.append(cell["power"])
        return gap

    def caught_pct(self):
        # decoded / (decoded + missed): some cells send their ID more often than every 0.94 s, so counting
        # gaps is exact where "expected = duration / 0.94 s" is not
        return 100.0 * self.decoded / (self.decoded + self.missed) if self.decoded else 0.0

    def line(self):
        return "%.0f s: %d decoded, %d missed (%.1f%% caught), longest gap %.1f s, restarts %d" % (
            time.time() - self.t_start, self.decoded, self.missed, self.caught_pct(), self.longest, self.restarts)


def track(args, arfcn):
    freq = downlink(arfcn)
    if freq is None:
        sys.exit("ARFCN %d is not a GSM downlink channel" % arfcn)
    radio = Radio(args)
    stats = TrackStats()
    C.info("Tracking ARFCN %d (%.1f MHz), gain %s. Ctrl-C to stop and show the summary."
           % (arfcn, freq / 1e6, "AGC" if args.agc else "%g" % args.gain))
    rx = radio.tune(freq)
    seen, last_msg = 0, time.time()
    next_stats = time.time() + args.stats_every if args.stats_every > 0 else None
    log = open_log(args.log)
    try:
        while True:
            seen_before = seen
            seen, msgs = new_messages(rx, seen)
            if seen > seen_before:
                last_msg = time.time()
            for m in msgs:
                cell = si3_cell(blob_of(m), arfcn, freq)
                if not cell:
                    continue
                gap = stats.add(cell)
                print(cell_line(cell, gap if gap is not None else time.time() - stats.t_start), flush=True)
                if log:
                    log.write("%s,%d,%d,%d,%d,%d,%s,%s\n" % (C.utc_iso(), arfcn, cell["cid"], cell["lac"], cell["mcc"],
                                                            cell["mnc"], cell["power"], "" if gap is None else "%.3f" % gap))
                    log.flush()
            if next_stats and time.time() >= next_stats:
                C.info(stats.line())
                next_stats = time.time() + args.stats_every
            if time.time() - last_msg > 2.0:
                stats.restarts += 1
                C.warn("%s  no decoder output for 2 s - restarting the receiver" % C.now_stamp())
                rx = radio.tune(freq)
                seen, last_msg = 0, time.time()
            time.sleep(0.02)
    except KeyboardInterrupt:
        print("")
    finally:
        C.ignore_ctrl_c()
        radio.close()
        if log:
            log.close()
    track_summary(args, arfcn, freq, stats)
    return 0


def track_multi(args, arfcns):
    """Track several ARFCNs: the radio visits each in turn. The first visit to each (and every
    --full-every visits after) waits for its Cell ID (SI3, sent about once a second); the visits in between
    are a quick check - just the FCCH+SCH sync lock (a few hundred ms) to confirm the cell is still on air.
    One line per visit, so the dashboard can log every cycle."""
    chans = []
    for a in arfcns:
        f = downlink(a)
        if f is None:
            C.warn("ARFCN %d is not a GSM downlink channel - skipped" % a)
        else:
            chans.append((a, f))
    if not chans:
        sys.exit("no valid ARFCN to track")
    C.heading("GSM tracking   %d ARFCNs: %s   (one visit each in turn)" % (len(chans), " ".join(str(a) for a, _f in chans)))
    C.info("quick sync check on each visit, full Cell ID decode on the first visit and every %d visits. gain %s. "
           "Ctrl-C to stop." % (args.full_every, "AGC" if args.agc else "%g" % args.gain))
    radio = Radio(args)
    st = {a: {"visits": 0, "cell": None, "stats": TrackStats(), "synced": 0, "nosync": 0} for a, _f in chans}
    log = open_log(args.log)
    t_all = time.time()
    try:
        while True:
            for arfcn, freq in chans:
                s_ = st[arfcn]
                s_["visits"] += 1
                full = s_["cell"] is None or s_["visits"] % args.full_every == 1 or args.full_every <= 1
                t0 = time.time()
                rx = radio.tune(freq)
                seen, cell, synced = 0, None, False
                limit = args.dwell if full else args.sync_secs
                while time.time() - t0 < limit:
                    if not synced and rx.synced():
                        synced = True
                        if not full:
                            break
                    seen, msgs = new_messages(rx, seen)
                    for m in msgs:
                        c = si3_cell(blob_of(m), arfcn, freq)
                        if c:
                            cell = c
                    if cell:
                        synced = True
                        break
                    if full and not synced and time.time() - t0 > args.sync_secs:
                        break                       # no GSM sync at all: do not wait for a Cell ID
                    time.sleep(0.02)
                took = time.time() - t0
                if synced:
                    s_["synced"] += 1
                else:
                    s_["nosync"] += 1
                if cell:
                    gap = s_["stats"].add(cell)
                    s_["cell"] = cell
                    print(cell_line(cell, gap), flush=True)
                    if log:
                        log.write("%s,%d,%d,%d,%d,%d,%s,%s\n" % (C.utc_iso(), arfcn, cell["cid"], cell["lac"],
                                                                cell["mcc"], cell["mnc"], cell["power"],
                                                                "" if gap is None else "%.3f" % gap))
                        log.flush()
                known = s_["cell"]
                what = ("Cell ID %d LAC %d %s %03d-%02d power %s" % (
                    cell["cid"], cell["lac"], cell["operator"] or "?", cell["mcc"], cell["mnc"],
                    cell["power"] if cell["power"] is not None else "-") if cell else
                        ("synced" + (" (cell %d)" % known["cid"] if known else "") if synced else "NO SYNC"))
                print("%s  #%d ARFCN %d  %.1fs  %s: %s" % (
                    C.c(C.now_stamp(), "grey"), s_["visits"], arfcn, took, "full decode" if full else "quick check",
                    C.c(what, "green" if cell else ("grey" if synced else "red"))), flush=True)
    except KeyboardInterrupt:
        print("")
    finally:
        C.ignore_ctrl_c()
        radio.close()
        if log:
            log.close()
    t = C.Table(["ARFCN", "Cell ID", "Operator", "LAC", "Visits", "Synced", "No sync", "Cell IDs decoded"])
    for arfcn, _f in chans:
        s_ = st[arfcn]
        c = s_["cell"]
        t.add([arfcn, c["cid"] if c else "-", c["operator"] if c else "-", c["lac"] if c else "-", s_["visits"],
               s_["synced"], s_["nosync"], s_["stats"].decoded])
    t.show("GSM multi-ARFCN tracking summary   (%.0f s)" % (time.time() - t_all))
    return 0


def open_log(path):
    if not path:
        return None
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    fh = open(path, "a")
    if new:
        fh.write("utc,arfcn,cell_id,lac,mcc,mnc,power,gap_s\n")
    return fh


def track_summary(args, arfcn, freq, s):
    run = time.time() - s.t_start
    pct = s.caught_pct()
    pw = ("%.1f (%d to %d)" % (sum(s.power) / len(s.power), min(s.power), max(s.power))) if s.power else "-"
    t = C.Table(["ARFCN", "MHz", "Operator", "MCC-MNC", "LAC", "Cell ID", "Decoded", "Missed", "Caught",
                 "Longest gap", "First after", "Restarts", "Power avg (min to max)"],
                align={k: "right" for k in ("ARFCN", "MHz", "LAC", "Cell ID", "Decoded", "Missed", "Caught",
                                            "Longest gap", "First after", "Restarts")})
    if not s.cells:
        t.add([arfcn, "%.1f" % (freq / 1e6), "-", "-", "-", ("none decoded", "red"), 0, 0, ("0%", "red"),
               "-", "-", s.restarts, "-"])
    for cid, x in s.cells.items():
        t.add([arfcn, "%.1f" % x["mhz"], C.op_cell(x["operator"]), "%03d-%02d" % (x["mcc"], x["mnc"]), x["lac"],
               (cid, "green+bold"), s.decoded, s.missed, ("%.1f%%" % pct, C.rate_colour(pct)),
               "%.1f s" % s.longest, "%.1f s" % (s.t_first - s.t_start) if s.t_first else "-", s.restarts, pw])
    t.show("GSM tracking summary   (%.0f s%s)" % (run, ", " + args.label if args.label else ""))
    if args.summary_csv:
        path = os.path.expanduser(args.summary_csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        with open(path, "a") as fh:
            if new:
                fh.write("start_utc,label,arfcn,gain,runtime_s,decoded,missed,caught_pct,longest_gap_s,restarts,"
                         "first_decode_s,power_avg,cell_ids\n")
            fh.write("%s,%s,%d,%s,%.1f,%d,%d,%.1f,%.2f,%d,%s,%s,%s\n" % (
                C.utc_iso(s.t_start), args.label or "", arfcn, "agc" if args.agc else "%g" % args.gain, run,
                s.decoded, s.missed, pct, s.longest, s.restarts,
                "%.2f" % (s.t_first - s.t_start) if s.t_first else "",
                "%.1f" % (sum(s.power) / len(s.power)) if s.power else "", "/".join(str(k) for k in s.cells)))
        C.info("summary row added to %s" % path)


# ------------------------------------------------------------------------------------ chunked band scan
def read_scan_csv(path):
    """A scan CSV written by write_scan_csv -> {arfcn: cell dict} (last row per ARFCN wins)."""
    found = {}
    try:
        import csv
        with open(path, newline="") as fh:
            for row in csv.DictReader(fh):
                try:
                    a = int(row["arfcn"])
                    found[a] = {"mhz": float(row["mhz"]), "operator": row["operator"], "mcc": int(row["mcc"]),
                                "mnc": int(row["mnc"]), "lac": int(row["lac"]), "cid": int(row["cell_id"]),
                                "power": None if row["power"] in ("", "None") else float(row["power"]),
                                "seen": 1}
                except (KeyError, ValueError):
                    continue
    except OSError:
        pass
    return found


def show_found(found, title):
    t = C.Table(["ARFCN", "MHz", "Operator", "MCC-MNC", "LAC", "Cell ID", "Power"],
                align={"ARFCN": "right", "MHz": "right", "LAC": "right", "Cell ID": "right", "Power": "right"})
    order = sorted(found, key=lambda a: (BANDS["1800"].count(a) > 0, a < 900, a))
    for a in order:
        x = found[a]
        t.add([a, "%.1f" % x["mhz"], C.op_cell(x["operator"]), "%03d-%02d" % (x["mcc"], x["mnc"]), x["lac"],
               (x["cid"], "green+bold"), x["power"] if x["power"] is not None else "-"])
    t.show(title)


def scan_chunked(args, channels):
    """Scan a large channel list in chunks, each in a fresh process. GNU Radio does not fully free a flowgraph's
    memory, so a long single-process scan eventually dies with std::bad_alloc (it stopped at ARFCN 748 on the
    1800 band). A fresh process per chunk reclaims it completely, so the whole band always finishes."""
    parts = [channels[i:i + args.chunk] for i in range(0, len(channels), args.chunk)]
    master_csv = args.csv or os.path.join(tempfile.mkdtemp(prefix="gsmscan_"), "cells.csv")
    if os.path.exists(master_csv):
        os.remove(master_csv)
    pcap_dir = tempfile.mkdtemp(prefix="gsmpcap_")
    chunk_pcaps = []
    C.info("Scanning %d channels in %d chunks of up to %d, a fresh process each (so a GNU Radio memory leak "
           "cannot stop the band)." % (len(channels), len(parts), args.chunk))
    try:
        for idx, part in enumerate(parts, 1):
            C.heading("Chunk %d of %d: ARFCN %d-%d" % (idx, len(parts), part[0], part[-1]))
            cmd = [sys.executable, "-u", os.path.abspath(__file__), "--arfcn"] + [str(a) for a in part]
            cmd += ["--csv", master_csv, "--_child", "--dwell", str(args.dwell),
                    "--sync-secs", str(args.sync_secs), "--passes", str(args.passes)]
            if getattr(args, "timing", False):
                cmd += ["--timing"]
            if args.agc:
                cmd.append("--agc")
            else:
                cmd += ["--gain", str(args.gain)]
            if args.bw:
                cmd += ["--bw", str(args.bw)]
            if args.verbose:
                cmd.append("--verbose")
            if not C.colour_on():
                cmd.append("--no-color")
            if getattr(args, "no_pcap", False):
                cmd.append("--no-pcap")
            else:
                p = os.path.join(pcap_dir, "chunk_%02d.pcapng" % idx)
                cmd += ["--pcap", p]
                chunk_pcaps.append(p)
            r = subprocess.run(cmd)
            if r.returncode and r.returncode != 0:
                C.warn("chunk %d exited with code %d - carrying on with the next chunk" % (idx, r.returncode))
    except KeyboardInterrupt:
        C.clear_status()
        C.warn("stopped - showing what was found so far")
    found = read_scan_csv(master_csv)
    show_found(found, "GSM cells found across the whole scan: %d" % len(found))
    if args.csv:
        C.info("cells in %s" % master_csv)
    if chunk_pcaps and not getattr(args, "no_pcap", False):
        out = args.pcap or pcap_out.default_path("gsm_scan")
        try:
            n = pcap_out.merge([p for p in chunk_pcaps if os.path.exists(p)], out)
            C.info("%d messages saved to %s (open with Wireshark)" % (n, out))
        except Exception as e:                       # noqa: BLE001
            C.warn("could not merge the chunk pcaps (%s)" % e)
    return 0


# --------------------------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="GSM cell scanner and tracker (BladeRF + gr-gsm).",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--band", choices=sorted(BANDS), help="scan every channel of a band (900, 1800 or all)")
    what.add_argument("--arfcn", type=int, nargs="+",
                      help="one ARFCN = track it; several = scan them")
    ap.add_argument("--gain", type=float, default=20.0,
                    help="receive gain in dB (default 20; 40 overloads the radio near strong cells)")
    ap.add_argument("--agc", action="store_true", help="use the radio's automatic gain control instead of --gain")
    ap.add_argument("--bw", type=float, default=None,
                    help="analog filter bandwidth in Hz (default 2e6). Narrow it (e.g. 300e3) when a strong "
                         "neighbouring channel overloads the radio")
    ap.add_argument("--track", action="store_true",
                    help="with several --arfcn: track them all (visit each in turn) instead of scanning them")
    ap.add_argument("--full-every", type=int, default=10,
                    help="track several: full Cell ID decode every N visits per ARFCN, quick sync check between "
                         "(default 10)")
    ap.add_argument("--scan", action="store_true",
                    help="with one --arfcn: scan it once (cell identity, then stop) instead of tracking it")
    ap.add_argument("--timing", action="store_true", help="print how long each cell took to decode its Cell ID")
    ap.add_argument("--dwell", type=float, default=2.5, help="scan: longest wait per channel in s (default 2.5)")
    ap.add_argument("--sync-secs", type=float, default=1.2,
                    help="scan: leave a channel after this long without GSM sync (default 1.2)")
    ap.add_argument("--passes", type=int, default=1, help="scan: number of passes (default 1, 0 = until Ctrl-C)")
    ap.add_argument("--chunk", type=int, default=120,
                    help="scan a band in chunks of this many channels, each in a fresh process (default 120; "
                         "0 = one process, the old way). Stops a GNU Radio memory leak killing a long scan")
    ap.add_argument("--_child", dest="child", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--verbose", action="store_true", help="scan: also list channels with no GSM signal")
    ap.add_argument("--csv", default=None, help="scan: append the cells found to this CSV file")
    ap.add_argument("--label", default=None, help="track: name for this run in the summary and CSV")
    ap.add_argument("--log", default=None, help="track: CSV file with one row per decoded cell ID")
    ap.add_argument("--summary-csv", default="~/field/track_summary.csv",
                    help="track: CSV file the summary row is added to (default ~/field/track_summary.csv)")
    ap.add_argument("--stats-every", type=float, default=60.0,
                    help="track: print a statistics line every N s (default 60, 0 = off)")
    pcap_out.add_args(ap)
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    C.stop_on_first_ctrl_c()
    stopped = stop_other_scanners()
    if stopped:
        C.warn("stopped another scanner that was using the radio (pid %s)" % " ".join(map(str, stopped)))
    PCAP[0] = pcap_out.open_from_args(args, "gsm_scan" if (args.band or (len(args.arfcn) > 1 and not args.track) or args.scan)
                                     else "gsm_track")
    try:
        if args.band:
            if args.chunk and not args.child and len(BANDS[args.band]) > args.chunk:
                return scan_chunked(args, BANDS[args.band])
            return scan(args, BANDS[args.band])
        if len(args.arfcn) == 1 and not args.scan:
            return track(args, args.arfcn[0])
        if args.track:
            return track_multi(args, list(dict.fromkeys(args.arfcn)))
        return scan(args, args.arfcn)
    finally:
        pcap_out.report(PCAP[0])


if __name__ == "__main__":
    sys.exit(main())

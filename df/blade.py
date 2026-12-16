"""Direction finding (DF) on the BladeRF 2.0 micro's two coherent receive channels.

A new, separate tool - it does not change any of the decoding tools. It holds ONE target frequency (found
first by the decoders: an EARFCN, an ARFCN or a Wi-Fi channel) and compares the same signal arriving at two
antennas on RX1 and RX2. The phase difference between them gives a BEARING to the transmitter (an angle), with
a confidence number. It does not give a position: cross bearings from two places, or move (the drone), to
pinpoint. Build/test it now; calibrate it when the antenna rig exists.

    sudo python3 df/blade.py --mhz 2437 --spacing 0.06 --mac 30:67:a1:a5:46:90   # a Wi-Fi AP (ties MAC to bearing)
    sudo python3 df/blade.py --earfcn 1617 --spacing 0.19      # a 4G cell found by lte/decode.py
    sudo python3 df/blade.py --arfcn 13 --spacing 0.16         # a 2G cell found by gsm/scan.py
    sudo python3 df/blade.py --nr-arfcn 628032 --spacing 0.04  # a 5G cell found by nr/decode.py
    sudo python3 df/blade.py --uarfcn 10737 --psc 123 --spacing 0.06  # a 3G cell (PSC-gated) from umts/decode.py
    sudo python3 df/blade.py --mhz 942.6 --spacing 0.16 --cal 0 # point at a known source to find the cable offset
    python3 df/blade.py --selftest                              # no radio: checks the maths

    sudo python3 df/blade.py --channel 6 --mac 30:67:a1:a5:46:90 --spacing 0.06   # MAC-GATED: only this Wi-Fi device
    sudo python3 df/blade.py --earfcn 6300 --pci 21 --spacing 0.18  # PCI-GATED: only this cell (flags a clone)

Direction-find whatever the decoders found: give a Wi-Fi AP's MAC (with its --mhz), or a cell by its channel
number (--earfcn 4G, --arfcn 2G, --nr-arfcn / --gscn 5G). Every bearing in the CSV is tagged with what it is.

MAC-gated Wi-Fi DF (--channel + --mac): instead of pointing at a frequency and measuring whatever is loudest,
this decodes the channel and measures the bearing ONLY from the bursts your target MAC transmits, so it ignores
every other device sharing that channel. You learn the MAC from wifi/watch.py / wifi/decode.py first. Two
antennas required. 2.4 GHz: 802.11b frames (1/2 Mbps - most beacons) and OFDM frames; 5 GHz: OFDM. The bearing
is taken over the last --average captures that heard the target; --save-iq lock keeps the target's own bursts as IQ.

PCI-gated cell DF (--earfcn + --pci): many towers share one EARFCN. This folds the target PCI's sync (PSS/SSS)
over 5 ms and measures the bearing ONLY from that cell, separating towers on the same frequency. If TWO towers
share the PCI (same frequency, same PCI, different place), it reports a bearing for each and flags it - that is
the signature of a cloned / fake base station. Get the PCI from lte/decode.py first. Two antennas required.
For a single (non-cloned) cell the bearing is then refined on the cell's CRS reference pilots - knowing the PCI
fixes where those pilots sit in every slot, so thousands of reference points feed the bearing instead of the
PSS alone. It is much steadier and lands every slot; capturing wider (the MIB's bandwidth) gives more pilots.

Antennas:
  * two matched antennas, one on RX1 and one on RX2, the SAME length of the SAME cable to each (any difference
    in cable length is a fixed phase offset - measure it once with --cal and pass it back with --cal-phase).
  * spacing must be <= half a wavelength at the target, or the bearing is ambiguous. The tool warns if it is not.
    Half wavelengths: 800 MHz ~19 cm, 1800 MHz ~8 cm, 2600 MHz ~5.8 cm, 2.4 GHz ~6.2 cm, 5 GHz ~3 cm.

One baseline (two antennas) cannot tell front from back, nor left+angle from right+angle: you get the angle off
the line between the antennas, mirrored. Moving, or a third antenna, resolves it. That is expected.
"""
import argparse
import os
import sys

if __name__ == "__main__":       # run as a file (python3 df/blade.py): import from the repository folder
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import core.common as C
import lte.decode as L

# The code lives in the df/ library (see df/__init__.py); this file keeps the command line and every old
# name, so `python3 df/blade.py ...` works as before and `import df.blade as D` gives D.bearing, D.GSM_FS, ...
from df.bearing import (_dial, bearing)
from df.cal import (_apply_cal)
from df.channels import (gscn_to_mhz, gsm_arfcn_to_mhz, nr_arfcn_to_mhz)
from df.consts import (CLONE_MIN_COH, CLONE_MIN_FRAC, CRS_MIN_COH, C_LIGHT, GSM_ETS, GSM_FRAME, GSM_FS, GSM_RS,
    GSM_SCH_THR, GSM_SPS, LTE_FS, NDBPS, NR_PSS_THR, RATE, STOP, SWITCH, UMTS_TARGET_MIN, WIFI_RATE, _CAP_RATE,
    _RATE_NRB)
from df.dsp import (_channel_only, _dc_notch)
from df.gate.gsm import (_GSM_TPL, _GsmTracker, _gsm_bursts, _gsm_cfo, _gsm_conv, _gsm_crc10, _gsm_decode_sch,
    _gsm_ets_template, _gsm_instances, _gsm_one_burst, _gsm_viterbi, _rev6, gsm_mod, gsm_sch_bits)
from df.gate.lte import (_FASTSYNC_ON, _cap_rate_for, _cell_instances, _crs_bearing, _enable_fastsync)
from df.gate.nr import (_NRSlice, _nr_label_beams, _nr_scs_for, _nr_ssb_bursts)
from df.gate.umts import (_umts_bursts, _umts_instances)
from df.gate.wifi import (WifiDF, _EnergyGate, _active_regions, _annotate, _burst_cross, _dsss_frame_samples,
    _ofdm_frame_samples, _stream_block, _to_20msps, _wifi_bearing, wifi_iq_slice, wifi_target_bursts)
from df.output import (_cell_bursts_writer, _print_stats, _write_cell_bursts, _write_gsm_bursts, _write_nr_bursts,
    _write_umts_bursts)
from df.run.freq import (run)
from df.run.gsm import (run_gsm_gated, run_gsm_stream)
from df.run.lte import (run_cell_gated)
from df.run.nr import (run_nr_gated, run_nr_stream)
from df.run.target import (resolve_target)
from df.run.umts import (run_umts_gated)
from df.run.watch import (watch_targets)
from df.run.wifi import (_wifi_setup, run_wifi_gated, run_wifi_stream)
from df.tests.basic import (_synth, selftest)
from df.tests.gsm import (gsm_gated_selftest, gsm_stream_selftest)
from df.tests.lte import (cell_gated_selftest, crs_bearing_selftest)
from df.tests.nr import (nr_gated_selftest, nr_stream_selftest)
from df.tests.umts import (umts_gated_selftest)
from df.tests.wifi import (gated_selftest, stream_selftest)

__all__ = ["CLONE_MIN_COH", "CLONE_MIN_FRAC", "CRS_MIN_COH", "C_LIGHT", "GSM_ETS", "GSM_FRAME", "GSM_FS", "GSM_RS",
           "GSM_SCH_THR", "GSM_SPS", "LTE_FS", "NDBPS", "NR_PSS_THR", "RATE", "STOP", "SWITCH", "UMTS_TARGET_MIN",
           "WIFI_RATE", "WifiDF", "_CAP_RATE", "_EnergyGate", "_FASTSYNC_ON", "_GSM_TPL", "_GsmTracker", "_NRSlice",
           "_RATE_NRB", "_active_regions", "_annotate", "_apply_cal", "_burst_cross", "_cap_rate_for",
           "_cell_bursts_writer", "_cell_instances", "_channel_only", "_crs_bearing", "_dc_notch", "_dial",
           "_dsss_frame_samples", "_enable_fastsync", "_gsm_bursts", "_gsm_cfo", "_gsm_conv", "_gsm_crc10",
           "_gsm_decode_sch", "_gsm_ets_template", "_gsm_instances", "_gsm_one_burst", "_gsm_viterbi",
           "_nr_label_beams", "_nr_scs_for", "_nr_ssb_bursts", "_ofdm_frame_samples", "_print_stats", "_rev6",
           "_stream_block", "_synth", "_to_20msps", "_umts_bursts", "_umts_instances", "_wifi_bearing",
           "_wifi_setup", "_write_cell_bursts", "_write_gsm_bursts", "_write_nr_bursts", "_write_umts_bursts",
           "bearing", "cell_gated_selftest", "crs_bearing_selftest", "gated_selftest", "gscn_to_mhz",
           "gsm_arfcn_to_mhz", "gsm_gated_selftest", "gsm_mod", "gsm_sch_bits", "gsm_stream_selftest",
           "nr_arfcn_to_mhz", "nr_gated_selftest", "nr_stream_selftest", "resolve_target", "run", "run_cell_gated",
           "run_gsm_gated", "run_gsm_stream", "run_nr_gated", "run_nr_stream", "run_umts_gated", "run_wifi_gated",
           "run_wifi_stream", "selftest", "stream_selftest", "umts_gated_selftest", "watch_targets", "wifi_iq_slice",
           "wifi_target_bursts"]
__all__ += ["C", "L"]                                 # some callers use D.C / D.L too


def main():
    ap = argparse.ArgumentParser(description="Direction finding on the BladeRF's two coherent RX channels.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--mhz", type=float, default=None, help="target frequency in MHz")
    ap.add_argument("--earfcn", type=int, default=None, help="4G LTE cell by EARFCN (instead of --mhz)")
    ap.add_argument("--arfcn", type=int, default=None, help="2G GSM cell by ARFCN")
    ap.add_argument("--nr-arfcn", dest="nr_arfcn", type=int, default=None,
                    help="5G NR cell by NR-ARFCN (as the neighbour lists give it)")
    ap.add_argument("--gscn", type=int, default=None, help="5G NR cell by GSCN (alternative to --nr-arfcn)")
    ap.add_argument("--pci", type=int, default=None, help="with --earfcn: gate the bearing to ONLY this LTE cell "
                    "(by PCI), separating towers that share the frequency and flagging a cloned PCI")
    ap.add_argument("--uarfcn", type=int, default=None, help="3G UMTS cell by DL UARFCN")
    ap.add_argument("--psc", type=int, default=None, help="with --uarfcn: gate the bearing to ONLY this 3G cell (its "
                    "primary scrambling code 0-511), separating cells on the same channel and flagging a clone")
    ap.add_argument("--bsic", type=int, default=None, help="with --arfcn: gate the bearing to ONLY this 2G cell "
                    "(its own SCH/FCCH sync bursts, BSIC checked)")
    ap.add_argument("--mac", default=None, help="Wi-Fi device MAC. With --channel: gate the bearing to ONLY this "
                    "device's bursts. With --mhz: just a label on the bearing")
    ap.add_argument("--channel", type=int, default=None, help="Wi-Fi channel for MAC-gated DF (needs --mac)")
    ap.add_argument("--band", choices=("2.4", "5", "6"), default="2.4", help="band of --channel (default 2.4)")
    ap.add_argument("--label", default=None, help="free-text label recorded with every bearing")
    ap.add_argument("--spacing", type=float, default=0.06, help="antenna spacing in metres (default 0.06)")
    ap.add_argument("--gain", type=float, default=40.0, help="RX gain for both channels (default 40)")
    ap.add_argument("--secs", type=float, default=0.1, help="capture length per bearing in s (default 0.1)")
    ap.add_argument("--cal-phase", type=float, default=0.0,
                    help="known cable phase offset in radians (from a --cal run)")
    ap.add_argument("--cal-file", default=None, metavar="JSON",
                    help="per-frequency zero offsets saved by the dashboard (overrides --cal-phase for those)")
    ap.add_argument("--cal", type=float, default=None, metavar="DEG",
                    help="calibrate: point the array at a source of known bearing DEG and read the offset")
    ap.add_argument("--csv", default=os.path.join(C.field_dir(), "df.csv"),
                    help="append bearings to this CSV (default ~/field/df.csv, resolved to the real user even "
                         "under sudo so the dashboard reads the same file)")
    ap.add_argument("--target", default=None, metavar="FILE",
                    help="point at a cell the decoder handed over: read its fingerprint (EARFCN, PCI, CFO, "
                         "bandwidth, Cell ID) from this file (lte/decode.py --df-target). With several in the "
                         "file, add --pci (and/or --earfcn) to choose.")
    ap.add_argument("--average", type=int, default=5, metavar="N",
                    help="PCI-gated DF (and MAC-gated Wi-Fi DF): average over the last N captures for a steadier "
                         "bearing on a stationary target (default 5; 1 = no averaging, most responsive for a "
                         "moving platform). Shows the spread so motion is still visible.")
    ap.add_argument("--bw-rb", dest="bw_rb", type=int, default=None, metavar="RB",
                    help="cell bandwidth in resource blocks (6/15/25/50/75/100) for PCI-gated DF: captures wider "
                         "so far more CRS pilots feed the bearing. Set automatically from --target; this forces "
                         "it without a handover file.")
    ap.add_argument("--watch-target", dest="watch_target", default=None, metavar="FILE",
                    help="follow the modem's handover: poll this file (modems/calyx_scan.py --pick writes it) and "
                         "direction-find whichever cell it names, switching automatically when the pick changes")
    ap.add_argument("--poll", type=float, default=2.0,
                    help="with --watch-target: seconds between checks of the handover file (default 2)")
    ap.add_argument("--timing", action="store_true",
                    help="print how long each reading takes (capture + acquire + bearing) to size the chunk")
    ap.add_argument("--save-iq", dest="save_iq", choices=("none", "lock", "all"), default="none",
                    help="save the target's raw IQ to --iq-dir: 'lock' = a short slice each time the bearing locks "
                         "(coherence >=0.5), 'all' = every reading, 'none' = off (default). The dashboard pulls "
                         "these into the recording zip as the ground-truth evidence for the target.")
    ap.add_argument("--iq-dir", dest="iq_dir", default="~/field/iq",
                    help="folder for IQ recordings (default ~/field/iq)")
    ap.add_argument("--iq-every", dest="iq_every", type=float, default=5.0,
                    help="with --save-iq lock: at most one slice saved per this many seconds (default 5)")
    ap.add_argument("--iq-max-gb", dest="iq_max_gb", type=float, default=20.0,
                    help="keep the IQ folder under this many GB, deleting the oldest df_/dfwifi_ recordings (default 20)")
    ap.add_argument("--stream", action="store_true",
                    help="MAC-gated Wi-Fi DF, BSIC-gated 2G DF and PCI-gated 5G DF: listen continuously (rolling buffer) instead of "
                         "record-decode-repeat; "
                         "--secs is then the block analysed at a time. Falls back to capture mode if it cannot start")
    ap.add_argument("--ofdm-only", dest="ofdm_only", action="store_true",
                    help="2.4 GHz Wi-Fi DF: the target sends no 802.11b frames (its standards have no 'b') - record "
                         "at 20 Msps and skip the 802.11b search, about 2-3x faster")
    ap.add_argument("--workers", type=int, default=3,
                    help="with --stream: decode this many blocks in parallel processes (default 3; the mini PC has 4 "
                         "cores, one is left for the radio stream and the dashboard)")
    ap.add_argument("--no-energy-gate", action="store_true",
                    help="Wi-Fi --stream: decode every block, even ones with nothing above the noise floor")
    ap.add_argument("--reacquire", type=float, default=10.0,
                    help="2G/5G --stream: do the full search again every this many seconds while following the "
                         "cell (spots a second transmitter with the same ID, new beams; default 10)")
    ap.add_argument("--buffer", type=float, default=2.0,
                    help="with --stream: seconds of raw IQ kept in the rolling buffer (default 2); anything older "
                         "that was not analysed in time is dropped and counted")
    ap.add_argument("--selftest", action="store_true", help="check the maths with a synthetic signal, no radio")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    if args.selftest:
        rc = selftest()
        print("")
        rc = gated_selftest() or rc
        print("")
        rc = stream_selftest() or rc
        print("")
        rc = cell_gated_selftest() or rc
        print("")
        rc = nr_gated_selftest() or rc
        print("")
        rc = gsm_gated_selftest() or rc
        print("")
        rc = gsm_stream_selftest() or rc
        print("")
        rc = nr_stream_selftest() or rc
        print("")
        rc = umts_gated_selftest() or rc
        print("")
        return crs_bearing_selftest() or rc
    C.stop_on_first_ctrl_c()
    args._fp = None
    args._watch = None
    if args.watch_target:
        return watch_targets(args)
    if args.target:
        import core.df_target as df_target
        try:
            fp, allf = df_target.read_target(args.target, pci=args.pci, earfcn=args.earfcn)
        except (OSError, ValueError) as e:
            C.warn("could not read the handover file %s (%s)" % (args.target, e))
            return 2
        if fp is None:
            C.warn("the handover file has %d cells - say which with --pci (and --earfcn if needed):" % len(allf))
            for f in allf:
                C.info("    --pci %s --earfcn %s   %s" % (f.get("pci"), f.get("earfcn"), df_target.label(f)))
            return 2
        args.earfcn = fp.get("earfcn")
        args.pci = fp.get("pci")
        args._fp = fp
        if args.earfcn is None or args.pci is None:
            C.warn("the handover target has no EARFCN/PCI - nothing to point at")
            return 2
        C.info("handover: pointing at %s%s" % (df_target.label(fp),
               ("  CFO %+.0f Hz" % fp["cfo_hz"]) if fp.get("cfo_hz") is not None else ""))
    if args.channel is not None and args.mac:
        return run_wifi_gated(args)
    if args.earfcn is not None and args.pci is not None:
        return run_cell_gated(args)
    if args.nr_arfcn is not None and args.pci is not None:
        if getattr(args, "stream", False):
            r = run_nr_stream(args)
            if r is not None:
                return r
            C.warn("falling back to record-decode-repeat")
        return run_nr_gated(args)
    if args.uarfcn is not None and args.psc is not None:
        return run_umts_gated(args)
    if args.uarfcn is not None:
        import umts.phy as U
        args.mhz = U.uarfcn_mhz(args.uarfcn)
        if args.mhz is None:
            C.warn("UARFCN %d is not a 3G downlink channel" % args.uarfcn)
            return 2
    if args.arfcn is not None and args.bsic is not None:
        if getattr(args, "stream", False):
            r = run_gsm_stream(args)
            if r is not None:
                return r
            C.warn("falling back to record-decode-repeat")
        return run_gsm_gated(args)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

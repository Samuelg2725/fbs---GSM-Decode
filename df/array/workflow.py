"""4-antenna array: the steps the tools share - calibrate, read lined-up samples, bearings, command-line options."""
import json
import math
import os
import time

import core.common as C
from df.array.cal import apply_cal, cal_burst, correct_splitter, judge, load_splitter, measure
from df.array.config import config_path, load_config, pick_roles, save_config
from df.array.control import set_state
from df.array.doa import bearing
from df.array.gating import gate, target_freq
from df.array.geometry import CH_NAMES
from df.consts import C_LIGHT
from df.radio.array import ArrayRadio
from df.radio.sim import SimRadio


# ---------------------------------------------------------------------------------------------------- workflow
def capture_cal(radio, rate, secs=0.25, settle=0.3):
    """Calibration signal on, wait, take secs of all four channels, signal off -> (measurements, clip fractions)."""
    n = int(rate * secs)
    sig = cal_burst(int(rate * 0.5))
    radio.cal_on(sig)
    try:
        time.sleep(settle if isinstance(radio, ArrayRadio) else 0)
        if isinstance(radio, ArrayRadio):
            t_end = time.time() + secs + 3
            a0 = radio.head()
            while radio.head() < a0 + n and time.time() < t_end:
                time.sleep(0.01)
            a = radio.head() - n - int(rate * 0.01)
        else:
            a = 0
        X = radio.read(a, n)
        clip = radio.clipped(a, n)
    finally:
        radio.cal_off()
    if X is None:
        raise RuntimeError("calibration capture was overwritten before it was read")
    return measure(X, rate), clip



def print_meas(meas, rate):
    print("  %-6s %13s %9s %9s %8s %7s %7s %9s %10s" % ("chan", "start offset", "delay", "phase", "gain", "coh",
                                                         "S/N", "jitter", "drift"))
    for k, m in enumerate(meas):
        print("  %-6s %+8d smp %7.2fns %+8.1fd %+6.1fdB %7.3f %5.0fdB %7.2fd %+8.3fHz"
              % (CH_NAMES[k], m["lag"], m["frac"] / rate * 1e9, math.degrees(m["phase"]),
                 20 * math.log10(m["gain"] + 1e-12), m["coh"], m["snr_db"] if k else float("nan"), m["jitter_deg"], m["drift_hz"]))



def print_rows(rows):
    ok_all = True
    for check, ch, val, ok, why in rows:
        ok_all &= bool(ok)
        print("  %s  %-26s %-8s %-14s %s" % (C.c("PASS", "green") if ok else C.c("FAIL", "red"), check, ch, val,
                                              "" if ok else "- " + why))
    return ok_all



def write_live(rec):
    path = os.path.join(C.field_dir(), "array_df_live.json")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(rec, f)
        os.replace(tmp, path)
    except OSError:
        pass



def df_once(radio, cal, tech, ident, freq, rate, secs, pos, geom, method):
    """One reading: newest `secs` of all four channels lined up and calibrated -> gated covariances -> bearings."""
    n = int(rate * secs)
    if isinstance(radio, ArrayRadio):
        extra = max(cal["lag"])
        t_end = time.time() + secs + 3
        a0 = radio.head()
        while radio.head() < a0 + n and time.time() < t_end:
            time.sleep(0.01)
        a = radio.head() - n - extra - int(rate * 0.005)
    else:
        a = 0
    X = radio.read(a, n, cal["lag"])
    if X is None:
        return None
    Y = apply_cal(X, cal)
    lam = C_LIGHT / freq
    res = []
    for g in gate(tech, Y, ident, freq):
        b = bearing(g["R"], pos, lam, geom, method)
        b.update({"inst": g["inst"], "label": g["label"], "bursts": g["n"], "R": g["R"]})
        res.append(b)
    return res



# ------------------------------------------------------------------------------------------- shared command line
def add_common_args(ap):
    g = ap.add_argument_group("blades")
    g.add_argument("--a", help="serial of blade A (decode + calibration transmitter + master clock)")
    g.add_argument("--b", help="serial of blade B (array channels 1, 2)")
    g.add_argument("--c", help="serial of blade C (array channels 3, 4)")
    g.add_argument("--save", action="store_true", help="remember these serials / geometry in ~/field/array.json")
    g.add_argument("--clock", choices=["chain", "own"], default=None,
                   help="chain (default): A CLK OUT -> B CLK IN, B CLK OUT -> C CLK IN on U.FL leads; "
                        "own: each blade on its own clock (only to test - bearings drift)")
    g.add_argument("--cal-tx", dest="cal_tx", choices=["A", "none"], default="A",
                   help="calibration signal from blade A TX1 (default) or none = your own signal into the splitter")
    g.add_argument("--tx-above-min", dest="tx_above_min", type=int, default=0,
                   help="raise A's calibration level this many dB above its lowest (if the check says S/N is low)")
    g.add_argument("--gain", type=int, default=None, help="RX gain dB on all four (default 30; fixed once calibrated)")
    g.add_argument("--yes", action="store_true", help="do not wait for Enter at the cable steps")
    g.add_argument("--sim", action="store_true", help="no hardware: a simulated array (to try the steps)")
    g.add_argument("--control", action="store_true",
                   help="run from the dashboard: the cable steps wait for its buttons instead of Enter")
    t = ap.add_argument_group("target / frequency")
    t.add_argument("--mhz", type=float, help="just a frequency (array_check)")
    t.add_argument("--earfcn", type=int, help="4G channel (with --pci)")
    t.add_argument("--arfcn", type=int, help="2G channel (with --bsic)")
    t.add_argument("--uarfcn", type=int, help="3G channel (with --psc)")
    t.add_argument("--nr-arfcn", dest="nr_arfcn", type=int, help="5G SSB channel (with --pci)")
    t.add_argument("--pci", type=int)
    t.add_argument("--bsic", type=int)
    t.add_argument("--psc", type=int)



def resolve_target(args):
    """-> (tech or None, channel number, identity, freq_hz)."""
    for tech, ch, idn in (("lte", "earfcn", "pci"), ("gsm", "arfcn", "bsic"), ("umts", "uarfcn", "psc"),
                          ("nr", "nr_arfcn", "pci")):
        num = getattr(args, ch, None)
        if num is not None:
            return tech, num, getattr(args, idn, None), target_freq(tech, num)
    if args.mhz:
        return None, None, None, args.mhz * 1e6
    return None, None, None, None



def setup(args):
    """Blade roles (+ save), the clock mode and gain from array.json when not given. -> (roles, cfg)."""
    cfg = load_config()
    roles, notes = pick_roles(args, cfg, plugged=[] if args.sim else None)
    if not args.sim:
        bl = C.list_blades()
        C.info("BladeRFs plugged in: %d" % len(bl))
        for b in bl:
            who = [k for k, s in roles.items() if s == b["serial"]]
            C.info("  %s  usb %s  %s Mbit/s  %s" % (b["serial"], b["usb"], b["speed_mbps"],
                                                   ("= blade " + who[0]) if who else "(not in the array)"))
            if b["speed_mbps"] and b["speed_mbps"] < 5000:
                C.warn("    ^ on a USB 2 port/cable - move it to a blue USB 3 port, or it will drop samples")
        for n in notes:
            C.info("  " + n)
        missing = [k for k in "ABC" if not roles.get(k)]
        if missing:
            raise SystemExit("need three blades: no serial for blade %s. Plug them in (bladeRF-cli -p lists them) "
                             "or give --a/--b/--c." % "/".join(missing))
        if len(set(roles.values())) < 3:
            raise SystemExit("blades A, B, C must be three different serials")
    args.clock = args.clock or cfg.get("clock", "chain")
    args.gain = args.gain if args.gain is not None else cfg.get("gain", 30)
    if args.save:
        cfg.update({k: v for k, v in roles.items() if v})
        cfg["clock"] = args.clock
        for k in ("geometry", "spacing", "positions"):
            if getattr(args, k, None) is not None:
                cfg[k] = getattr(args, k)
        save_config(cfg)
        C.info("saved to %s" % config_path())
    return roles, cfg



def open_radio(args, roles, freq, rate, scene=None):
    if args.sim:
        return SimRadio(freq, rate, scene, lags=(0, 0, 2345, 2345)).start()
    C.info("starting blades B and C at %.3f MHz, %.3f Msps, gain %d dB, clock %s"
           % (freq / 1e6, rate / 1e6, args.gain, args.clock))
    return ArrayRadio(roles, freq, rate, args.gain, args.clock, args.cal_tx, args.tx_above_min).start()



def cal_step(args, radio, rate, use_splitter=True):
    """Measure through the splitter -> (meas, clip, rows). The splitter's own port offsets are taken out when
    df/array/check.py --splitter measured them near this frequency."""
    if getattr(args, "control", False):
        set_state(step="calibrating", text="measuring through the splitter...", choices=[], needs_a=True)
    try:
        meas, clip = capture_cal(radio, rate)
    except RuntimeError as e:
        if "would not open" in str(e) and "blade A" in str(e):
            raise SystemExit("%s\n  -> blade A is busy (the decode is using it). Stop the decode on the dashboard for "
                             "the calibration (a few seconds) and start it again after, or use --cal-tx none with "
                             "your own steady signal into the splitter." % e)
        raise
    corr = load_splitter(radio.freq) if use_splitter else None
    if corr:
        correct_splitter(meas, corr)
        C.info("  splitter port offsets taken out (measured at %.0f MHz, %s)" % (corr["mhz"], corr.get("utc", "?")))
    elif use_splitter:
        C.info("  (no splitter port measurement near %.0f MHz: up to ~4 deg per port stays in - df/array/check.py "
               "--splitter fixes that)" % (radio.freq / 1e6))
    print_meas(meas, rate)
    rows = judge(meas, clip=clip)
    if getattr(args, "control", False):
        set_state(cal=[{"chan": CH_NAMES[k], "offset": m["lag"], "delay_ns": m["frac"] / rate * 1e9,
                        "phase_deg": math.degrees(m["phase"]), "gain_db": 20 * math.log10(m["gain"] + 1e-12),
                        "coh": m["coh"], "snr_db": None if k == 0 else m["snr_db"], "jitter_deg": m["jitter_deg"],
                        "drift_hz": m["drift_hz"]} for k, m in enumerate(meas)],
                  checks=[{"check": r[0], "chan": r[1], "value": r[2], "ok": bool(r[3]), "why": r[4]} for r in rows],
                  splitter=corr)
    return meas, clip, rows

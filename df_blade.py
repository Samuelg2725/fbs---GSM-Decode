#!/usr/bin/env python3
"""Direction finding (DF) on the BladeRF 2.0 micro's two coherent receive channels.

A new, separate tool - it does not change any of the decoding tools. It holds ONE target frequency (found
first by the decoders: an EARFCN, an ARFCN or a Wi-Fi channel) and compares the same signal arriving at two
antennas on RX1 and RX2. The phase difference between them gives a BEARING to the transmitter (an angle), with
a confidence number. It does not give a position: cross bearings from two places, or move (the drone), to
pinpoint. Build/test it now; calibrate it when the antenna rig exists.

    sudo python3 df_blade.py --mhz 2437 --spacing 0.06 --mac 30:67:a1:a5:46:90   # a Wi-Fi AP (ties MAC to bearing)
    sudo python3 df_blade.py --earfcn 1617 --spacing 0.19      # a 4G cell found by lte_decode.py
    sudo python3 df_blade.py --arfcn 13 --spacing 0.16         # a 2G cell found by gsm_arfcn_fast.py
    sudo python3 df_blade.py --nr-arfcn 628032 --spacing 0.04  # a 5G cell found by nr_decode.py
    sudo python3 df_blade.py --uarfcn 10737 --psc 123 --spacing 0.06  # a 3G cell (PSC-gated) from umts_decode.py
    sudo python3 df_blade.py --mhz 942.6 --spacing 0.16 --cal 0 # point at a known source to find the cable offset
    python3 df_blade.py --selftest                              # no radio: checks the maths

    sudo python3 df_blade.py --channel 6 --mac 30:67:a1:a5:46:90 --spacing 0.06   # MAC-GATED: only this Wi-Fi device
    sudo python3 df_blade.py --earfcn 6300 --pci 21 --spacing 0.18  # PCI-GATED: only this cell (flags a clone)

Direction-find whatever the decoders found: give a Wi-Fi AP's MAC (with its --mhz), or a cell by its channel
number (--earfcn 4G, --arfcn 2G, --nr-arfcn / --gscn 5G). Every bearing in the CSV is tagged with what it is.

MAC-gated Wi-Fi DF (--channel + --mac): instead of pointing at a frequency and measuring whatever is loudest,
this decodes the channel and measures the bearing ONLY from the bursts your target MAC transmits, so it ignores
every other device sharing that channel. You learn the MAC from wifi_watch.py / wifi_decode.py first. Two
antennas required. 2.4 GHz: 802.11b frames (1/2 Mbps - most beacons) and OFDM frames; 5 GHz: OFDM. The bearing
is taken over the last --average captures that heard the target; --save-iq lock keeps the target's own bursts as IQ.

PCI-gated cell DF (--earfcn + --pci): many towers share one EARFCN. This folds the target PCI's sync (PSS/SSS)
over 5 ms and measures the bearing ONLY from that cell, separating towers on the same frequency. If TWO towers
share the PCI (same frequency, same PCI, different place), it reports a bearing for each and flags it - that is
the signature of a cloned / fake base station. Get the PCI from lte_decode.py first. Two antennas required.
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
import json
import math
import os
import sys
import time

import numpy as np

import common as C
import lte_decode as L
import lte_fastsync                                   # faster PSS/SSS (same answers) - see install() below

C_LIGHT = 299792458.0
_FASTSYNC_ON = [False]


def _enable_fastsync():
    """Swap in the vectorised PSS/SSS search (lte_fastsync) for the cell-gated DF loop. The PCI-gated bearing
    folds the PSS and confirms the SSS on every reading; the stock routines rebuild the SSS references tens of
    thousands of times per call, which on the field mini PC made each bearing take ~3 s instead of well under
    one. The fast versions give identical answers (lte_fastsync self-tests against the originals). Idempotent."""
    if not _FASTSYNC_ON[0]:
        try:
            lte_fastsync.install()
            _FASTSYNC_ON[0] = True
        except Exception as e:                       # noqa: BLE001
            C.warn("could not enable the fast PSS/SSS search (%s) - bearings will be slower" % e)
RATE = 2e6                   # 2 Msps is plenty: we only need the carrier's phase, not to decode it
SWITCH = "switch"            # run_cell_gated returns this when the watched handover target changed
STOP = "stop"               # ...and this when the user pressed Ctrl-C while watching


def gsm_arfcn_to_mhz(n):
    """GSM downlink centre of an ARFCN (900 and DCS 1800), in MHz, or None."""
    if 1 <= n <= 124:
        return 935.0 + 0.2 * n                       # P-GSM 900: 935.2 - 959.8
    if 975 <= n <= 1023:
        return 935.0 + 0.2 * (n - 1024)              # E-GSM 900: 925.2 - 934.8
    if 512 <= n <= 885:
        return 1805.2 + 0.2 * (n - 512)              # DCS 1800: 1805.2 - 1879.8
    return None


def gscn_to_mhz(g):
    """5G synchronisation raster (TS 38.104): GSCN -> SSB centre frequency in MHz."""
    if g < 7499:
        nn, m = (g + 1) // 3, (g + 1) % 3 * 2 + 1
        return (nn * 1200e3 + m * 50e3) / 1e6
    return 3000.0 + (g - 7499) * 1.44


def nr_arfcn_to_mhz(a):
    """5G global frequency raster (TS 38.104): NR-ARFCN -> frequency in MHz (as in the neighbour lists)."""
    if a < 600000:
        return a * 5 / 1000.0
    return 3000.0 + (a - 600000) * 15 / 1000.0


def resolve_target(args):
    """Work out the frequency to direction-find, and a label saying WHAT it is, from whichever identity was
    given (a Wi-Fi AP's MAC needs --mhz too; a cell is given by its channel number). -> (freq_mhz, label)."""
    label_bits = []
    freq_mhz = args.mhz
    if args.earfcn is not None:
        freq_mhz = L.earfcn_to_mhz(args.earfcn)
        label_bits.append("LTE EARFCN %d" % args.earfcn)
    elif args.arfcn is not None:
        freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
        label_bits.append("GSM ARFCN %d" % args.arfcn)
    elif args.nr_arfcn is not None:
        freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
        label_bits.append("5G NR-ARFCN %d" % args.nr_arfcn)
    elif args.gscn is not None:
        freq_mhz = gscn_to_mhz(args.gscn)
        label_bits.append("5G GSCN %d" % args.gscn)
    elif getattr(args, "uarfcn", None) is not None:
        label_bits.append("3G UARFCN %d" % args.uarfcn)       # args.mhz was set from it in main()
    if args.mac:
        label_bits.insert(0, "AP %s" % args.mac)
    if args.label:
        label_bits.append(args.label)
    return freq_mhz, " ".join(label_bits)


def bearing(x1, x2, spacing_m, freq_hz, cal_phase=0.0):
    """Phase difference between two coherent channels -> (bearing_deg, confidence 0..1, dphi_rad).
    bearing is the angle off the array boresight (0 = broadside, +/-90 = end-fire), mirrored left/right."""
    n = min(len(x1), len(x2))
    x1, x2 = x1[:n], x2[:n]
    # cross-correlation: angle of mean(conj(x1)*x2) is the average phase of x2 relative to x1, weighted by power
    cross = np.vdot(x1, x2) / n                      # conj(x1) . x2 / n
    p = (np.vdot(x1, x1).real * np.vdot(x2, x2).real) ** 0.5 / n
    coh = abs(cross) / p if p > 0 else 0.0           # coherence 0..1: how steady the phase is = confidence
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    lam = C_LIGHT / freq_hz
    s = dphi * lam / (2 * math.pi * spacing_m)       # sin(theta)
    if s > 1:
        s = 1.0
    elif s < -1:
        s = -1.0
    return math.degrees(math.asin(s)), float(coh), dphi


def _synth(angle_deg, spacing_m, freq_hz, n=200000, snr_db=20.0, cable_phase=0.0, seed=0):
    """Two channels of a test signal arriving at a known angle, for --selftest (no radio)."""
    rng = np.random.default_rng(seed)
    lam = C_LIGHT / freq_hz
    dphi = 2 * math.pi * spacing_m * math.sin(math.radians(angle_deg)) / lam + cable_phase
    base = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)   # unknown modulation
    noise = 10 ** (-snr_db / 20.0)
    x1 = base + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    x2 = base * np.exp(1j * dphi) + noise * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return x1.astype(np.complex64), x2.astype(np.complex64)


def selftest():
    ok = True
    for freq, sp in ((942.6e6, 0.16), (2437e6, 0.06), (1800e6, 0.08)):
        lam = C_LIGHT / freq
        for ang in (-60, -30, 0, 25, 55):
            x1, x2 = _synth(ang, sp, freq, cable_phase=0.3, seed=ang + int(freq))
            # the cable offset must be calibrated out first (here we know it is 0.3 rad)
            got, coh, _ = bearing(x1, x2, sp, freq, cal_phase=0.3)
            err = abs(got - ang)
            good = err < 3.0 and coh > 0.9
            ok = ok and good
            print("  %6.0f MHz  spacing %.0f mm (lam/2=%.0f mm)  true %+3d deg -> %+6.1f deg  coh %.2f  %s"
                  % (freq / 1e6, sp * 1000, lam / 2 * 1000, ang, got, coh, "ok" if good else "FAIL"))
    # spacing too wide -> ambiguous, should warn (sin out of range folds); just show it
    print("ambiguity check: at 2600 MHz a 16 cm spacing is > lam/2 (%.0f mm) - bearings there are not unique"
          % (C_LIGHT / 2600e6 / 2 * 1000))
    print("\nself-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def run(args):
    freq_mhz, target = resolve_target(args)
    if not freq_mhz:
        C.warn("give a target: --mhz, --earfcn (4G), --arfcn (2G), --nr-arfcn / --gscn (5G), or --selftest")
        return 2
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.1f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    C.info("DF on %s%.1f MHz (lambda %.0f mm, spacing %.0f mm), %s. Ctrl-C to stop."
           % (target + " - " if target else "", freq_mhz, lam * 1000, args.spacing * 1000,
              "calibration (point at a known bearing)" if args.cal is not None else "bearing"))
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli per capture (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    # the zero offset ("zero here" in the dashboard) saved for this channel
    if args.arfcn is not None:
        _apply_cal(args, "gsm:%d" % args.arfcn)
    elif args.nr_arfcn is not None:
        _apply_cal(args, "nr:%d" % args.nr_arfcn)
    elif args.earfcn is not None:
        _apply_cal(args, "lte:%d" % args.earfcn)
    # a GSM carrier is only 200 kHz wide: keep just that channel, so the 2G neighbours either side (inside the
    # 2 Msps capture) cannot pull the bearing. 5G/LTE keep the whole capture (their carrier is wider than it).
    keep_hz = 100e3 if args.arfcn is not None else None
    if keep_hz:
        C.info("2G: bearing from this 200 kHz channel only (neighbouring ARFCNs filtered out)")
    cals = []
    try:
        while True:
            raw = L.capture_raw(freq_hz, RATE, args.secs, args.gain, True, args.gain)
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0)
            x2 = L._to_iq(raw, 2)
            if keep_hz:
                x1, x2 = _channel_only(x1, RATE, keep_hz), _channel_only(x2, RATE, keep_hz)
            br, coh, dphi = bearing(x1, x2, args.spacing, freq_hz, args.cal_phase)
            stamp = C.now_stamp()
            if args.cal is not None:
                # calibrating: the source is at known bearing args.cal; the offset is the measured dphi minus
                # the dphi that bearing would give, so store raw dphi corrected for the known angle
                want = 2 * math.pi * args.spacing * math.sin(math.radians(args.cal)) / lam
                off = (dphi + args.cal_phase) - want
                off = (off + math.pi) % (2 * math.pi) - math.pi
                cals.append(off)
                C.status("  calibrating at %+.0f deg: cable offset %.3f rad  (coh %.2f)  n=%d"
                         % (args.cal, float(np.mean(cals)), coh, len(cals)))
            else:
                bar = _dial(br)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                C.status("  %s  %s%.1f MHz  bearing %s %s  confidence %.2f"
                         % (stamp, target + "  " if target else "", freq_mhz,
                            C.c("%+5.1f deg" % br, col + "+bold"), bar, coh))
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), target.replace(",", " "), freq_mhz,
                                                               br, coh, dphi))
                    csv.flush()
    except KeyboardInterrupt:
        C.clear_status()
        if args.cal is not None and cals:
            print("\ncable phase offset = %.4f rad  (median of %d)  - pass it back as  --cal-phase %.4f"
                  % (float(np.median(cals)), len(cals), float(np.median(cals))))
    finally:
        C.ignore_ctrl_c()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0


def _channel_only(x, rate, half_bw_hz):
    """Zero everything further than half_bw_hz from the centre (FFT mask) - one narrow channel out of a capture.
    The same mask on both antennas keeps their phase difference intact."""
    n = len(x)
    if n == 0:
        return x
    X = np.fft.fft(x)
    f = np.fft.fftfreq(n, 1.0 / rate)
    X[np.abs(f) > half_bw_hz] = 0
    return np.fft.ifft(X).astype(np.complex64)


def _dc_notch(x, rate, half_hz):
    """Remove everything within half_hz of 0 Hz (the radio's DC offset / LO leakage, which drifts a little)."""
    X = np.fft.fft(x)
    f = np.fft.fftfreq(len(x), 1.0 / rate)
    X[np.abs(f) < half_hz] = 0
    return np.fft.ifft(X)


def _dial(deg):
    """A little text bearing bar from -90 to +90."""
    width = 21
    i = int(round((deg + 90) / 180.0 * (width - 1)))
    i = max(0, min(width - 1, i))
    return "[" + "-" * i + "|" + "-" * (width - 1 - i) + "]"


# ------------------------------------------------------- MAC-gated Wi-Fi DF (bearing to ONE device) ----
NDBPS = {6: 24, 9: 36, 12: 48, 18: 72, 24: 96, 36: 144, 48: 192, 54: 216}
WIFI_RATE = 20e6                 # capture at the OFDM rate so frame sample indices map straight onto the capture


def _ofdm_frame_samples(psdu, mbps):
    """How many 20 Msps samples an 802.11a/g frame spans: 400-sample preamble + 80 per OFDM data symbol."""
    ndbps = NDBPS.get(int(mbps), 24)
    nsym = max(1, -(-(16 + 8 * len(psdu) + 6) // ndbps))     # ceil
    return 400 + nsym * 80


LTE_FS = 1920000.0               # LTE sync sample rate (central 1.08 MHz carries PSS/SSS)
# A real cloned/fake cell transmits at comparable power to look legitimate. A reflection of the ONE real tower
# (off a wall, a building, furniture) arrives much weaker and from an apparent second direction - that is normal
# multipath, not a clone. So a second PCI instance is only treated as a possible clone when it is a solid
# fraction of the strongest instance's power AND reasonably coherent; weaker echoes are ignored, which also lets
# the CRS refinement (single-target only) kick in on the real tower.
CLONE_MIN_FRAC = 0.30            # second instance must be >= this fraction of the strongest's strength
CLONE_MIN_COH = 0.50             # ...and at least this coherent, before it counts as a possible clone
CRS_MIN_COH = 0.30               # use the CRS-pilot bearing (the better estimator) whenever it locks this well

# Capture rate for CRS-pilot DF, by the cell's bandwidth (resource blocks, from the decoded MIB). Wider capture
# = the cell's pilots run across more subcarriers = far more reference energy for the bearing. Capped at 15.36
# Msps (a 10 MHz / 50 RB cell); 75/100 RB cells are captured at that cap too (still vastly more pilots than the
# 6 RB central default). The PSS fold and clone separation always run at the 1.92 Msps centre, as before.
_CAP_RATE = {6: 1.92e6, 15: 3.84e6, 25: 7.68e6, 50: 15.36e6, 75: 15.36e6, 100: 15.36e6}
_RATE_NRB = {1.92e6: 6, 3.84e6: 15, 7.68e6: 25, 15.36e6: 50}


def _cap_rate_for(rb):
    """(capture rate, usable resource blocks) for a cell bandwidth. Unknown/None -> the 1.92 Msps centre."""
    if not rb:
        return LTE_FS, 6
    rate = _CAP_RATE.get(int(rb), 15.36e6)
    return rate, min(int(rb), _RATE_NRB[rate])


def _cell_instances(x1l, x2l, pci, offset_hz, spacing, freq_hz, cal_phase, max_inst=3):
    """At LTE rate, fold the target PCI's PSS over 5 ms on both antennas. Each distinct timing peak is one
    physical cell on that PCI+frequency (a clone transmits from elsewhere -> a second peak at a different time
    AND a different bearing). Returns a list of {phase, pci, bearing, coh, strength} strongest first."""
    import lte_sync as S
    nid2 = pci % 3
    tpl = S.pss_time(nid2)
    tpl = tpl / np.linalg.norm(tpl)
    corr = []
    for y in (x1l, x2l):
        y = np.asarray(y, dtype=np.complex128)
        if offset_hz:
            y = y * np.exp(-2j * np.pi * offset_hz * np.arange(len(y)) / S.FS)
        nf = 1 << (len(y) + len(tpl) - 2).bit_length()
        cr = np.fft.ifft(np.fft.fft(y, nf) * np.conj(np.fft.fft(tpl, nf)))[:len(y)]
        corr.append(cr)
    per = min(len(c) // S._PERIOD for c in corr)
    if per < 2:
        return []
    noise = float(np.median(np.abs(corr[0]) ** 2 + np.abs(corr[1]) ** 2)) + 1e-20   # per-sample floor
    folds = [(np.abs(c[:per * S._PERIOD]) ** 2).reshape(per, S._PERIOD).sum(axis=0) for c in corr]
    prof = folds[0] + folds[1]
    med = float(np.median(prof)) + 1e-20
    lam = C_LIGHT / freq_hz
    work = prof.copy()
    out = []
    for _ in range(max_inst):
        p = int(np.argmax(work))
        if work[p] < 3.0 * med:
            break
        idx = np.arange(p, per * S._PERIOD, S._PERIOD)
        c0, c1 = corr[0][idx], corr[1][idx]
        cross = np.vdot(c0, c1)                       # conj(c0).c1 : spatial phase between the two antennas
        denom = (np.vdot(c0, c0).real * np.vdot(c1, c1).real) ** 0.5 + 1e-20
        coh = float(abs(cross) / denom)
        dphi = math.atan2(cross.imag, cross.real) - cal_phase
        dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
        s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))
        det_pci = None
        try:
            nid1, score, pss_seq = S._confirm_sss(np.asarray(x1l, dtype=np.complex128), np.abs(corr[0]), p,
                                                  offset_hz, nid2)
            if score > 0:
                det_pci = 3 * nid1 + nid2
        except Exception:                            # noqa: BLE001
            det_pci = None
        # every 5 ms sync burst of this cell on its own: sample index (at S.FS), both antennas' correlation, and
        # its strength over the floor - so each burst gets its own time and bearing (df_bursts.csv)
        occ = [(int(i), complex(a), complex(b), 10 * math.log10((abs(a) ** 2 + abs(b) ** 2) / noise))
               for i, a, b in zip(idx, c0, c1)]
        out.append({"phase": p, "pci": det_pci, "bearing": math.degrees(math.asin(s)), "coh": coh,
                    "strength": float(prof[p] / med), "timing_ms": p / S.FS * 1e3, "occ": occ})
        lo, hi = max(0, p - 40), min(S._PERIOD, p + 40)
        work[lo:hi] = 0                              # blank this cell so the next loop finds a different one
    return out


def _crs_bearing(x1, x2, pci, offset_hz, rate, spacing, freq_hz, cal_phase, n_rb=None, ports=2, align=None,
                 align_win=False):
    """Bearing to ONE cell from its cell-specific reference signals (CRS) - the pilot tones every LTE cell sends
    on a fixed comb in EVERY slot. This is what "decoding helps the DF" really means: knowing the PCI tells us
    exactly which subcarriers carry this cell's pilots (comb offset = PCI mod 6), and the MIB's bandwidth tells
    us how wide that comb runs. We then have hundreds-to-thousands of known reference points per capture instead
    of the PSS's 62 subcarriers once per 5 ms, so the bearing is far steadier and lands every slot.

    We never need the pilot VALUES: both antennas receive the same transmitted pilot, so in the two-antenna
    cross-product conj(ant1)*ant2 the value cancels and only the antenna-to-antenna phase (the bearing) remains.
    Only the pilot POSITIONS are needed, and those come straight from the PCI. The slot alignment inside the
    capture buffer is unknown (each capture starts at an arbitrary moment), so we sweep it and keep the offset
    with the highest coherence. Returns {bearing, coh, n_re, align} or None."""
    import lte_cancel as K
    import scipy.fft as sf
    x1 = np.asarray(x1, dtype=np.complex64)
    x2 = np.asarray(x2, dtype=np.complex64)
    if offset_hz:
        ph = np.exp(-2j * np.pi * float(offset_hz) * np.arange(len(x1)) / float(rate)).astype(np.complex64)
        x1 = x1 * ph
        x2 = x2 * ph
    nfft, cp0, cp, slot_len = K.grid(rate)
    cap = {128: 6, 256: 15, 512: 25, 1024: 50, 1536: 75, 2048: 100}.get(nfft, 6)
    n_rb = int(min(n_rb or cap, cap))
    vshift = pci % 6
    m = np.arange(2 * n_rb)
    binmap = {}                                      # CRS pilot FFT bins at slot symbols 0 and 4 (ports 0 and 1)
    for l in (0, 4):
        s = set()
        for port in K.crs_ports_at(l, ports):
            kk = 6 * m + (K.crs_shift(port, l, 0) + vshift) % 6
            s.update(int(b) for b in K.bins_for(kk, n_rb, nfft))
        binmap[l] = np.array(sorted(s))

    def measure(off):
        slot_starts = np.arange(off, len(x1) - slot_len, slot_len)
        if len(slot_starts) < 2:
            return None
        if len(slot_starts) > 220:                   # cap the work; 220 slots (~110 ms) is plenty of pilots
            slot_starts = slot_starts[:220]
        cross, p1, p2, nre = 0j, 0.0, 0.0, 0
        for l in (0, 4):
            u = slot_starts + K.symbol_offset(l, nfft, cp0, cp)
            u = u[(u >= 0) & (u + nfft <= len(x1))]
            if len(u) == 0:
                continue
            idx = u[:, None] + np.arange(nfft)[None, :]
            a = sf.fft(x1[idx], axis=1, workers=-1)[:, binmap[l]]
            b = sf.fft(x2[idx], axis=1, workers=-1)[:, binmap[l]]
            cross += np.vdot(a, b)                    # conj(a).b : antenna-to-antenna phase, pilot value cancels
            p1 += float(np.vdot(a, a).real)
            p2 += float(np.vdot(b, b).real)
            nre += a.size
        if nre == 0 or p1 == 0 or p2 == 0:
            return None
        return cross, p1, p2, nre

    step = max(1, slot_len // 24)
    if align is None:
        offs = list(range(0, slot_len, step))         # full sweep: we do not know where the slots sit
    elif align_win:
        offs = sorted({(int(align) + d * step) % slot_len for d in range(-2, 3)})   # 5 offsets around the seed
    else:
        offs = [int(align) % slot_len]
    best = None
    for off in offs:
        r = measure(off)
        if r is None:
            continue
        cross, p1, p2, nre = r
        coh = abs(cross) / ((p1 * p2) ** 0.5 + 1e-20)
        if best is None or coh > best[0]:
            best = (coh, cross, nre, off, p1, p2)
    if best is None:
        return None
    coh, cross, nre, off, p1, p2 = best
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    lam = C_LIGHT / freq_hz
    s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))
    # cross (de-rotated by the cable offset) and the powers are returned too, so the caller can SUM them across
    # captures: the antenna-to-antenna phase is the same every capture, so summing averages out the noise that
    # flips a single reading across the wrap boundary near endfire.
    return {"bearing": math.degrees(math.asin(s)), "coh": float(coh), "n_re": int(nre), "align": int(off),
            "cross": complex(cross) * complex(math.cos(-cal_phase), math.sin(-cal_phase)), "p1": p1, "p2": p2}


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
    import lte_sync as S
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


def run_cell_gated(args):
    """PCI-gated LTE DF: a bearing to ONE cell tower (by PCI) on a given EARFCN, separating towers that share the
    frequency - and flagging two towers that share the PCI (a possible clone / fake base station)."""
    _enable_fastsync()                               # vectorised PSS/SSS: ~3 s/bearing -> under 1 s on the mini PC
    import lte_sync as S
    from lte_pci_search import resample_to_lte
    freq_mhz = L.earfcn_to_mhz(args.earfcn)
    if not freq_mhz:
        C.warn("could not turn EARFCN %d into a frequency" % args.earfcn)
        return 2
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    pci = args.pci
    _apply_cal(args, "lte:%s" % args.earfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    fp = getattr(args, "_fp", None)
    who = ""
    if fp:
        import df_target
        bits = []
        if fp.get("cell_id") is not None:
            bits.append("Cell ID %s" % fp["cell_id"])
        if fp.get("operator"):
            bits.append(fp["operator"])
        who = (" [%s]" % " ".join(bits)) if bits else ""
    C.info("PCI-gated DF: bearing to EARFCN %d PCI %d%s (%.1f MHz), separating towers on this frequency. Ctrl-C "
           "to stop." % (args.earfcn, pci, who, freq_mhz))
    if fp and fp.get("timing_ms") is not None:
        C.info("  decoder saw this cell at frame timing %.3f ms - a second PCI %d at a different timing AND "
               "direction is the clone to watch for" % (fp["timing_ms"], pci))
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    offset_hz = [0.0]
    if fp and fp.get("cfo_hz") is not None:
        offset_hz[0] = float(fp["cfo_hz"])           # seed the lock from the decoder's measured frequency error
    bw_rb = args.bw_rb or (fp.get("bandwidth_rb") if fp else None)
    cap_rate, crs_nrb = _cap_rate_for(bw_rb)
    if cap_rate > LTE_FS:
        C.info("  capturing %.2f MHz wide (%d RB) so the cell's CRS pilots across the band feed the bearing"
               % (cap_rate / 1e6, crs_nrb))
    # optionally keep the target's raw IQ as evidence: a short slice each time the bearing locks (good coherence),
    # so a capture can be re-decoded and the phase re-checked. The dashboard pulls these into the recording zip.
    iq_writer = iq_last = None
    if getattr(args, "save_iq", "none") != "none":
        try:
            import json as _json
            from lte_track import IQWriter
            iq_writer = IQWriter(args.iq_dir, args.iq_max_gb, prefix="df_")
            iq_last = [0.0]
            C.info("  saving target IQ to %s (%s)" % (args.iq_dir,
                   "every reading" if args.save_iq == "all" else "on lock, <=1 per %.0fs" % args.iq_every))
        except Exception as e:                           # noqa: BLE001  - IQ is optional, DF carries on
            C.warn("  could not start IQ saving: %s" % e)
            iq_writer = None

    def _save_iq(raw, coh):
        if iq_writer is None or raw is None:
            return
        now = time.time()
        if args.save_iq == "lock" and (coh is None or coh < 0.5 or now - iq_last[0] < args.iq_every):
            return
        iq_last[0] = now
        name = "df_e%d_pci%d_%s" % (args.earfcn, pci, time.strftime("%Y%m%d_%H%M%S", time.gmtime(now)))
        meta = {"global": {"core:datatype": "ci16_le", "core:sample_rate": cap_rate, "core:version": "1.0.0",
                           "core:num_channels": 2, "core:hw": "BladeRF 2.0 micro",
                           "core:description": "Direction-find target EARFCN %d PCI %d (%.1f MHz), RX1+RX2 "
                                               "interleaved per sample (I1 Q1 I2 Q2), 12-bit, full scale 2048."
                                               % (args.earfcn, pci, freq_mhz),
                           "lte:earfcn": args.earfcn, "lte:pci": pci, "lte:coherence": round(float(coh or 0), 3)},
                "captures": [{"core:sample_start": 0, "core:frequency": freq_hz,
                              "core:datetime": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now)) + "Z"}],
                "annotations": []}
        try:
            iq_writer.save(name, raw, meta)
        except Exception as e:                           # noqa: BLE001
            C.warn("  could not save IQ: %s" % e)
    bursts_fh = _cell_bursts_writer(args)
    from collections import deque
    crs_hist = deque(maxlen=max(1, args.average))     # recent CRS cross-vectors, summed for a steadier bearing
    # the CRS bearing's slow part is sweeping 24 slot-alignments each reading. The PSS fold already finds the
    # frame timing every reading, and the slot alignment is a fixed offset from it (the capture start shifts both
    # together), so after one full sweep we anchor to the PSS peak and then search only a small window - cutting
    # the bearing from seconds to a fraction of a second. A full sweep re-anchors periodically and on a lost lock.
    import lte_cancel as _K
    _slot_len = _K.grid(S.FS)[3]
    crs_anchor = [None]                               # (winning align - pss_phase % slot_len), constant per cell
    crs_count = [0]
    try:
        locked = [False]
        misses = [0]
        secs = max(args.secs, 0.12)
        last_poll = [0.0]
        timing = getattr(args, "timing", False)
        stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
                 "conf": [], "jitter": [], "last_beat": time.time()}
        while True:
            # following the modem's handover file: if its pick changed, hand back so main re-targets the SDR
            if getattr(args, "_watch", None) and time.time() - last_poll[0] >= getattr(args, "_watch_poll", 2.0):
                last_poll[0] = time.time()
                import df_target
                try:
                    nfp, _ = df_target.read_target(args._watch)
                except (OSError, ValueError):
                    nfp = None
                if nfp and (nfp.get("earfcn"), nfp.get("pci")) != args._watch_key:
                    return SWITCH
            t_cap = time.perf_counter()
            raw = L.capture_raw(freq_hz, cap_rate, secs, args.gain, True, args.gain)
            t_cap = time.perf_counter() - t_cap
            t_first = L.CAPTURE_T[0]                  # on-air time of the capture's first sample
            if raw is None:
                time.sleep(0.2)
                continue
            hi1 = L._to_iq(raw, 0)                    # at the capture rate: the wide grid for the CRS pilots
            hi2 = L._to_iq(raw, 2)
            x1 = resample_to_lte(hi1, cap_rate)       # the 1.92 MHz centre: PSS fold + clone separation, as before
            x2 = resample_to_lte(hi2, cap_rate)
            stats["readings"] += 1
            # the frequency-offset search is the slow part, so only run it to acquire (or re-acquire if the
            # target drops out for a while) - once locked, every reading is just the fast 5 ms fold
            t_acq = 0.0
            if not locked[0] or misses[0] >= 3:
                t0 = time.perf_counter()
                try:
                    res = S.search_cell(x1)
                    if res["hits"]:
                        offset_hz[0] = res["best_offset_hz"]
                        locked[0] = True
                        misses[0] = 0
                        stats["acquired"] += 1
                except Exception:                    # noqa: BLE001
                    pass
                t_acq = time.perf_counter() - t0
            t_bear = time.perf_counter()
            inst = _cell_instances(x1, x2, pci, offset_hz[0], args.spacing, freq_hz, args.cal_phase)
            misses[0] = 0 if any(i["pci"] in (pci, None) for i in inst) else misses[0] + 1
            tgt = [i for i in inst if i["pci"] in (pci, None)]
            if tgt:                                   # drop multipath/noise echoes so only real towers remain
                tgt.sort(key=lambda d: -d["strength"])
                smax = tgt[0]["strength"] or 1.0
                tgt = [tgt[0]] + [i for i in tgt[1:]
                                  if i["strength"] >= CLONE_MIN_FRAC * smax and i["coh"] >= CLONE_MIN_COH]
            C.clear_status()
            if not tgt:
                stats["notseen"] += 1
                seen = ", ".join("PCI %s" % i["pci"] for i in inst[:4]) or "none"
                C.status("  %s  EARFCN %d PCI %d: not seen (strongest here: %s)"
                         % (C.now_stamp(), args.earfcn, pci, seen))
            else:
                # refine the strongest (primary) instance with the CRS pilots - far more reference energy than
                # the PSS, so a steadier, higher-confidence bearing. Only the single-tower case: if the PCI shows
                # from two directions (a clone) the pilots of the two overlap and can't be told apart, so there
                # we keep the per-instance PSS bearings that DID separate them.
                crs = None
                if len(tgt) == 1:
                    try:
                        if cap_rate > LTE_FS:        # wide capture: use the full band's pilots (full sweep)
                            crs = _crs_bearing(hi1, hi2, pci, offset_hz[0], cap_rate, args.spacing, freq_hz,
                                               args.cal_phase, n_rb=crs_nrb)
                        else:
                            # seed the slot alignment from this reading's PSS peak; full-sweep only to (re)anchor
                            p = tgt[0].get("phase")
                            seed = None
                            if crs_anchor[0] is not None and p is not None:
                                seed = (p % _slot_len + crs_anchor[0]) % _slot_len
                            if seed is None or crs_count[0] % 30 == 0:
                                crs = _crs_bearing(x1, x2, pci, offset_hz[0], S.FS, args.spacing, freq_hz,
                                                   args.cal_phase)
                                if crs and p is not None:
                                    crs_anchor[0] = (crs["align"] - p % _slot_len) % _slot_len
                            else:
                                crs = _crs_bearing(x1, x2, pci, offset_hz[0], S.FS, args.spacing, freq_hz,
                                                   args.cal_phase, align=seed, align_win=True)
                                if crs is None or crs["coh"] < CRS_MIN_COH:   # seed missed: full sweep, re-anchor
                                    crs = _crs_bearing(x1, x2, pci, offset_hz[0], S.FS, args.spacing, freq_hz,
                                                       args.cal_phase)
                                    if crs and p is not None:
                                        crs_anchor[0] = (crs["align"] - p % _slot_len) % _slot_len
                            crs_count[0] += 1
                    except Exception:                # noqa: BLE001
                        crs = None
                    # the CRS bearing uses thousands of pilots across the band vs the PSS's handful, so it is the
                    # better estimator - prefer it whenever it has a usable lock, rather than only when it happens
                    # to beat the PSS confidence that reading (which made the display flip between the two).
                    if crs and crs["coh"] >= CRS_MIN_COH:
                        # sum the cross-vectors over the window: the antenna-to-antenna phase is the same every
                        # capture, so the sum reinforces the true bearing while the noise that flips single
                        # readings across the wrap boundary averages out. jitter = how much the window disagrees.
                        crs_hist.append((crs["cross"], crs["p1"], crs["p2"]))
                        scross = sum(h[0] for h in crs_hist)
                        sp1 = sum(h[1] for h in crs_hist)
                        sp2 = sum(h[2] for h in crs_hist)
                        mags = sum(abs(h[0]) for h in crs_hist) + 1e-20
                        dphi = math.atan2(scross.imag, scross.real)
                        dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                        s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))
                        r = abs(scross) / mags                       # 1 = steady, 0 = flipping
                        tgt[0]["bearing"] = math.degrees(math.asin(s))
                        tgt[0]["coh"] = abs(scross) / ((sp1 * sp2) ** 0.5 + 1e-20)
                        tgt[0]["crs_re"] = crs["n_re"]
                        tgt[0]["jitter"] = math.degrees((max(0.0, -2.0 * math.log(max(r, 1e-6)))) ** 0.5)
                        tgt[0]["navg"] = len(crs_hist)
                        # phase difference sitting near +-180 deg = the source is near endfire (along the antenna
                        # baseline) and the spacing is near the wrap limit, so readings flip to the mirror side
                        # and no amount of averaging settles it. The cure is geometry, not maths.
                        tgt[0]["near_wrap"] = abs(dphi) > 0.85 * math.pi
                    else:
                        crs_hist.clear()
                for k, i in enumerate(tgt):
                    col = "green" if i["coh"] > 0.6 else ("yellow" if i["coh"] > 0.3 else "grey")
                    # with more than one instance (same PCI, two directions) show each one's frame timing too, so
                    # the twins can be told apart and followed by (bearing, timing) - the decoder reports the same
                    # frame timing for the real cell
                    tag = "" if len(tgt) == 1 else (" #%d t=%.2fms" % (k + 1, i.get("timing_ms", 0.0)))
                    if i.get("crs_re"):
                        avg = ("  avg %d, jitter +-%.0f deg" % (i["navg"], i["jitter"])) if i.get("navg", 1) > 1 \
                            else ""
                        warn = C.c("  near endfire - reduce --spacing or rotate the antennas", "yellow") \
                            if i.get("near_wrap") else ""
                        extra = "  [CRS %d pilots]%s%s" % (i["crs_re"], avg, warn)
                    else:
                        extra = "  (strength %.0fx)" % i["strength"]
                    print("  %s  EARFCN %d PCI %d%s  bearing %s %s  confidence %.2f%s"
                          % (C.now_stamp(), args.earfcn, pci, tag,
                             C.c("%+5.1f deg" % i["bearing"], col + "+bold"), _dial(i["bearing"]), i["coh"],
                             extra), flush=True)
                    if csv:
                        csv.write("%s,LTE EARFCN %d PCI %d%s,%.3f,%.2f,%.3f,\n"
                                  % (C.utc_iso(), args.earfcn, pci, tag, freq_mhz, i["bearing"], i["coh"]))
                        csv.flush()
                if len(tgt) >= 2:
                    stats["clone"] += 1
                    of = (" of %s" % who.strip(" []")) if who else ""
                    C.warn("  PCI %d seen from %d DIFFERENT directions on the same frequency - possible cloned / "
                           "fake cell%s (a real cell is one tower = one bearing)" % (pci, len(tgt), of))
                try:
                    _write_cell_bursts(bursts_fh, args, pci, freq_mhz, tgt, t_first, args.spacing, lam,
                                       args.cal_phase)
                except Exception as e:               # noqa: BLE001 - the per-burst log never stops the DF
                    C.warn("  could not write the per-burst rows: %s" % e)
                stats["conf"].append(tgt[0]["coh"])
                if tgt[0].get("jitter") is not None:
                    stats["jitter"].append(tgt[0]["jitter"])
            _save_iq(raw, tgt[0]["coh"] if tgt else None)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + acquire %.0f ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)" % (t_cap * 1e3, t_acq * 1e3, t_bear * 1e3,
                       (t_cap + t_acq + t_bear) * 1e3, secs * 1e3, cap_rate / 1e6))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        _print_stats(stats)
        if getattr(args, "_watch", None):
            return STOP
    finally:
        C.ignore_ctrl_c()
        if bursts_fh is not None:
            bursts_fh.close()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0


# ------------------------------------------------------- PCI-gated 5G NR DF (bearing to ONE gNB) -------
NR_PSS_THR = 18.0                # sync peak threshold x average (nr_decode's default: noise alone peaks ~14)


def _nr_scs_for(freq_mhz):
    """SS/PBCH subcarrier spacing (kHz) on this frequency: 30 kHz in the TDD mid-bands (n77/n78/n40), 15 below."""
    import nr_decode as N
    b = N.band_of(freq_mhz)
    if b and b in N.BANDS:
        return N.BANDS[b]["scs"], b
    return (30 if freq_mhz > 2300 else 15), None


class _NRSlice(object):
    """Just enough of nr_decode.Band for its PSS correlation / SSB grid code: a capture taken at exactly
    256 x the SSB subcarrier spacing, centred on the SSB, so no resampling is needed."""

    def __init__(self, xs, scs_khz):
        self.scs = scs_khz * 1e3
        self.nfft = 256
        self.rate = self.nfft * self.scs
        self.m = self.nx = len(xs[0])
        self._y = list(xs)
        self.spec = [np.fft.fft(x) for x in xs]
        self.off_hz = 0.0

    def y(self):
        return self._y


def _nr_ssb_bursts(x1, x2, pci, scs_khz, freq_hz, spacing, lam, cal_phase, thr=NR_PSS_THR):
    """Every SS/PBCH block of THIS PCI in a two-antenna capture -> list of dicts (sample index, SNR dB, per-burst
    bearing, cross vector, powers). The PSS finds N_ID2 = PCI mod 3 candidates; the SSS must then say N_ID1 =
    PCI div 3, so another gNB on the same channel (any other PCI) never feeds the bearing. The bearing of a block
    uses all 4 of its OFDM symbols (PSS, SSS, PBCH) on the 240 SSB subcarriers of both antennas."""
    import nr_decode as N
    # we tune exactly to the SSB centre, so the radio's own LO leakage sits in the middle of the block - and it is the
    # SAME on both antennas (one shared LO), so on a weak cell it reads as a source dead ahead (0 deg, low confidence).
    # Remove each antenna's mean, and leave the few subcarriers around the centre out of the bearing.
    x1, x2 = _dc_notch(x1, 256 * scs_khz * 1e3, scs_khz * 250.0), _dc_notch(x2, 256 * scs_khz * 1e3, scs_khz * 250.0)
    band = _NRSlice([x1, x2], scs_khz)
    nid1, nid2 = pci // 3, pci % 3
    keep = np.ones(240)
    keep[117:124] = 0.0
    corr = [c for c in N.correlate(band) if c[0] == nid2][0][1]
    peaks = N.find_peaks(corr, thr, band.nfft, max_peaks=400)
    out = []
    for t, ratio in peaks:
        grids = N.ssb_grids(band, t, freq_hz)
        if grids is None:
            continue
        cand = N.sss_detect(grids, nid2, keep=3)
        if not cand or cand[0][0] != nid1:
            continue                                 # a different gNB that shares N_ID2 - not our target
        g1, g2 = grids[0] * keep, grids[1] * keep
        cross = complex(np.vdot(g1, g2))             # sum conj(RX1) * RX2 over the block (centre left out)
        p1 = float(np.vdot(g1, g1).real)
        p2 = float(np.vdot(g2, g2).real)
        dphi = math.atan2(cross.imag, cross.real) - cal_phase
        dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
        br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
        out.append({"t": t, "snr": 10 * math.log10(max(ratio, 1e-3)), "bearing": br, "dphi": dphi,
                    "cross": cross, "p1": p1, "p2": p2, "coh": abs(cross) / ((p1 * p2) ** 0.5 + 1e-30)})
    out.sort(key=lambda d: d["t"])
    _nr_label_beams(out, band.rate)
    return out


def _nr_label_beams(bursts, rate):
    """Name each block by its place in the 5 ms SSB burst set ("beam 1".."beam 8"): a gNB sends its blocks one
    after another on different beams at fixed positions in the half frame, so the same position = the same beam
    from one capture to the next. Positions are ordered starting after the largest empty gap."""
    if not bursts:
        return
    hf = rate * 0.005
    pos = [(b["t"] % hf) for b in bursts]
    tol = rate * 60e-6                               # blocks are >= ~140 us apart; 60 us groups the same slot
    centres = []
    for p in sorted(pos):
        for i, c in enumerate(centres):
            if min(abs(p - c), hf - abs(p - c)) < tol:
                break
        else:
            centres.append(p)
    centres.sort()
    if len(centres) > 1:
        gaps = [((centres[(i + 1) % len(centres)] - centres[i]) % hf, i) for i in range(len(centres))]
        start = (max(gaps)[1] + 1) % len(centres)
        centres = centres[start:] + centres[:start]
    for b, p in zip(bursts, pos):
        k = min(range(len(centres)), key=lambda i: min(abs(p - centres[i]), hf - abs(p - centres[i])))
        b["beam"] = k + 1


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


def run_nr_gated(args):
    """PCI-gated 5G DF: a bearing to ONE gNB (by PCI) on its SSB channel, from its own SS/PBCH blocks only."""
    freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    pci = args.pci
    scs, bname = _nr_scs_for(freq_mhz)
    rate = 256 * scs * 1e3
    _apply_cal(args, "nr:%d" % args.nr_arfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    label = "5G NR-ARFCN %d PCI %d" % (args.nr_arfcn, pci)
    C.info("PCI-gated 5G DF: bearing to %s (%.2f MHz%s, SSB %d kHz) from its own sync blocks only. Ctrl-C to stop."
           % (label, freq_mhz, ", " + bname if bname else "", scs))
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    from collections import deque
    hist = deque(maxlen=max(1, args.average))
    secs = max(args.secs, 0.045)                     # SSB bursts repeat every 20 ms: always catch two
    timing = getattr(args, "timing", False)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    try:
        while True:
            t_cap = time.perf_counter()
            raw = L.capture_raw(freq_hz, rate, secs, args.gain, True, args.gain)
            t_cap = time.perf_counter() - t_cap
            t_first = L.CAPTURE_T[0]
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0).astype(np.complex128)
            x2 = L._to_iq(raw, 2).astype(np.complex128)
            stats["readings"] += 1
            t_bear = time.perf_counter()
            bs = _nr_ssb_bursts(x1, x2, pci, scs, freq_hz, args.spacing, lam, args.cal_phase)
            C.clear_status()
            if not bs:
                stats["notseen"] += 1
                hist.clear()
                C.status("  %s  %s: no sync block from this PCI in %.0f ms" % (C.now_stamp(), label, secs * 1e3))
            else:
                if stats["acquired"] == 0:
                    stats["acquired"] = 1
                hist.append((sum(b["cross"] for b in bs), sum(b["p1"] for b in bs), sum(b["p2"] for b in bs)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                r = abs(sc) / mags
                jit = math.degrees((max(0.0, -2.0 * math.log(max(r, 1e-6)))) ** 0.5)
                nbeam = len({b.get("beam") for b in bs})
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d sync blocks, %d beam%s]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, len(bs),
                         nbeam, "" if nbeam == 1 else "s",
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                try:
                    _write_nr_bursts(bursts_fh, args.nr_arfcn, pci, freq_mhz, bs, t_first, rate)
                except Exception as e:               # noqa: BLE001
                    C.warn("  could not write the per-burst rows: %s" % e)
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + acquire 0 ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)" % (t_cap * 1e3, t_bear * 1e3, (t_cap + t_bear) * 1e3,
                                                        secs * 1e3, rate / 1e6))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        _print_stats(stats)
    finally:
        C.ignore_ctrl_c()
        if bursts_fh is not None:
            bursts_fh.close()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0


def run_nr_stream(args, stream=None, max_s=None):
    """Continuous PCI-gated 5G DF. The radio never stops: both antennas stream into a rolling buffer (--buffer s).
    The gNB is found once in the newest 45 ms (the full PSS search over the capture), which gives where its sync
    blocks sit and how often the burst set repeats (normally every 20 ms). From then on only the few ms of each
    period that hold its blocks are read and checked (PSS, then SSS must say this PCI), so every burst set gets
    a bearing, not 1 in 10. Searches again after 10 empty periods, when it falls behind the buffer, and every
    --reacquire s. Returns None if the stream cannot start (the caller falls back to record-decode-repeat)."""
    import iq_stream as Q
    from collections import deque
    freq_mhz = nr_arfcn_to_mhz(args.nr_arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    pci = args.pci
    scs, bname = _nr_scs_for(freq_mhz)
    rate = 256 * scs * 1e3
    if stream is None:
        _apply_cal(args, "nr:%d" % args.nr_arfcn)
    label = "5G NR-ARFCN %d PCI %d" % (args.nr_arfcn, pci)
    own = stream is None
    if own:
        try:
            stream = Q.open_stream(freq_hz, rate, args.gain, args.gain, buffer_s=args.buffer)
        except Exception as e:                       # noqa: BLE001
            C.warn("continuous stream could not start: %s" % e)
            return None
    ring = stream.ring
    C.info("PCI-gated 5G DF (continuous): bearing to %s (%.2f MHz%s, SSB %d kHz) from every one of its sync "
           "blocks. Ctrl-C to stop." % (label, freq_mhz, ", " + bname if bname else "", scs))
    C.info("  streaming %.2f Msps x 2 antennas into a %.1f s buffer; found once, then followed burst set by burst set"
           % (rate / 1e6, stream.buffer_s))
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    hist = deque(maxlen=max(1, args.average))
    reacq_s = float(getattr(args, "reacquire", 10.0) or 10.0)
    acq_n = int(0.045 * rate)
    blk = int(4 * (256 + 18) * scs / scs)            # one SS/PBCH block = 4 OFDM symbols at 256 + CP
    margin = int(rate * 100e-6)                      # +-100 us around the expected blocks
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    track = None                                     # {"next": abs index of the first block, "span", "period"}
    last_acq = 0.0
    start_head = ring.head
    pending = []
    delays, proc_ms = deque(maxlen=200), deque(maxlen=200)
    sets_seen, skipped, misses = 0, 0, 0
    counts = {"ok": 0, "miss": 0}
    acq_ms = 0.0
    t_report = t_stat = time.time()
    t_end = None if max_s is None else time.time() + max_s
    total = 0
    all_bursts = [] if max_s is not None else None

    def read(a, b):
        raw = ring.read(a, b)
        if raw is None:
            return None, None
        return ((raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0,
                (raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0)

    try:
        while t_end is None or time.time() < t_end:
            if stream.error:
                C.warn("stream stopped: %s" % stream.error)
                break
            busy = False
            if track is None or time.time() - last_acq >= reacq_s:
                if ring.head - start_head < acq_n:
                    time.sleep(0.005)
                    continue
                a = ring.head - acq_n
                x1, x2 = read(a, a + acq_n)
                if x1 is None:
                    continue
                t_a = time.perf_counter()
                bs = _nr_ssb_bursts(x1, x2, pci, scs, freq_hz, args.spacing, lam, args.cal_phase)
                acq_ms = (time.perf_counter() - t_a) * 1e3
                last_acq = time.time()
                busy = True
                if not bs:
                    stats["notseen"] += 1
                    track = None
                    C.status("  %s  %s: no sync block from this PCI in %.0f ms" % (C.now_stamp(), label,
                                                                                  acq_n / rate * 1e3))
                    continue
                ts = sorted(a + b["t"] for b in bs)
                hf = rate * 0.005
                # how often the burst set repeats: the smallest gap between blocks in the same place of the half
                # frame, rounded to 5 ms steps (20 ms unless the gNB is set otherwise)
                gaps = [q - p for p in ts for q in ts if q - p > rate * 0.004 and
                        min((q - p) % hf, hf - (q - p) % hf) < margin]
                period = int(round(min(gaps) / hf) * hf) if gaps else int(rate * 0.02)
                period = max(int(hf), period)
                # where each block sits in the period; the set starts after the largest empty gap (the capture can
                # begin in the middle of a set)
                rel = sorted({int(((t - ts[0]) % period) // max(1, margin // 2)) * max(1, margin // 2) for t in ts})
                if len(rel) > 1:
                    gaps_r = [((rel[(i + 1) % len(rel)] - rel[i]) % period, i) for i in range(len(rel))]
                    k0 = (max(gaps_r)[1] + 1) % len(rel)
                    rel = rel[k0:] + rel[:k0]
                start_rel = rel[0]
                span = (rel[-1] - start_rel) % period + blk + margin
                first = ts[0] + start_rel
                while first - period >= a:
                    first -= period
                in_set = [t for t in ts if 0 <= (t - first) % period < span]
                if track is None:
                    C.clear_status()
                    C.info("  %s  found %s: %d sync blocks in %.0f ms of air, burst set every %.0f ms, %d block%s "
                           "per set - following it" % (C.now_stamp(), label, len(bs), acq_n / rate * 1e3,
                                                     period / rate * 1e3, len(in_set), "" if len(in_set) == 1 else "s"))
                    for b in bs:
                        pending.append(dict(b, t=a + b["t"]))
                stats["acquired"] += 1
                nxt = first
                while nxt + span + margin <= ring.head - 1 and nxt <= ts[-1]:
                    nxt += period
                track = {"next": nxt, "span": span, "period": period}
                misses = 0
            if track is not None and ring.head >= track["next"] + track["span"] + margin:
                a = track["next"] - margin
                b = track["next"] + track["span"] + margin
                if a < ring.oldest():
                    skipped += 1
                    track = None
                    continue
                t_p = time.perf_counter()
                x1, x2 = read(a, b)
                bs = _nr_ssb_bursts(x1, x2, pci, scs, freq_hz, args.spacing, lam, args.cal_phase) \
                    if x1 is not None else []
                proc_ms.append((time.perf_counter() - t_p) * 1e3)
                busy = True
                sets_seen += 1
                if bs:
                    counts["ok"] += 1
                    misses = 0
                    first = a + min(x["t"] for x in bs)
                    # re-anchor on what was found (keeps us on the blocks as the clocks drift)
                    if abs(first - track["next"]) < margin:
                        track["next"] = first
                    now = time.time()
                    for x in bs:
                        x = dict(x, t=a + x["t"])
                        delays.append((now - stream.time_of(x["t"])) * 1e3)
                        pending.append(x)
                else:
                    counts["miss"] += 1
                    misses += 1
                track["next"] += track["period"]
                if misses >= 10:
                    stats["notseen"] += 1
                    C.status("  %s  %s: lost (10 burst sets missed) - searching again" % (C.now_stamp(), label))
                    track = None
                    continue
            now = time.time()
            if now - t_report >= 0.5 and pending:
                t_report = now
                main, pending = pending, []
                total += len(main)
                if all_bursts is not None:
                    all_bursts.extend(main)
                stats["readings"] += 1
                hist.append((sum(x["cross"] for x in main), sum(x["p1"] for x in main), sum(x["p2"] for x in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                jit = math.degrees((max(0.0, -2.0 * math.log(max(abs(sc) / mags, 1e-6)))) ** 0.5)
                _nr_label_beams(main, rate)
                nbeam = len({x.get("beam") for x in main})
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                C.clear_status()
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d sync blocks, %d beam%s]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, len(main),
                         nbeam, "" if nbeam == 1 else "s",
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
                if bursts_fh is not None:
                    try:
                        base = min(x["t"] for x in main)
                        _write_nr_bursts(bursts_fh, args.nr_arfcn, pci, freq_mhz,
                                         [dict(x, t=x["t"] - base) for x in main], stream.time_of(base), rate,
                                         mode="stream")
                    except Exception as e:           # noqa: BLE001
                        C.warn("  could not write the per-burst rows: %s" % e)
            if now - t_stat >= 1.0:
                t_stat = now
                tot = max(1, ring.head - start_head)
                per = track["period"] if track else int(rate * 0.02)
                expect = tot / float(per)
                behind = ring.head - ((track["next"] + track["span"] + margin) if track else ring.head)
                dl = sorted(delays) or [float("nan")]
                pm = sorted(proc_ms) or [float("nan")]
                C.info("  stream: %.2f Msps  buffer %.1f s  behind %.0f ms  analysed %.0f%% of air time  "
                       "skipped %.1f s  gaps %d (%.0f ms)  block %.0f ms decoded in %.1f ms x 1 workers  "
                       "bursts %d  delay med %.0f ms  burst sets found %d / missed %d  search %.0f ms"
                       % (rate / 1e6, stream.buffer_s, max(0, behind) / rate * 1e3,
                          min(100.0, 100.0 * sets_seen / max(1.0, expect)), skipped * per / rate,
                          stream.overruns, stream.gap_samples / rate * 1e3, per / rate * 1e3, pm[len(pm) // 2],
                          total, dl[len(dl) // 2], counts["ok"], counts["miss"], acq_ms))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
            if not busy:
                time.sleep(0.002)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    finally:
        _print_stats(stats)
        if own:
            C.ignore_ctrl_c()
            stream.close()
        if bursts_fh is not None:
            bursts_fh.close()
        if csv:
            csv.close()
    if all_bursts is not None:
        return {"bursts": all_bursts, "counts": counts, "sets": sets_seen,
                "expect": (ring.head - start_head) / float(track["period"] if track else rate * 0.02)}
    return 0


def nr_stream_selftest(seconds=4.0):
    """Continuous 5G DF without a radio: 0.2 s of simulated air (PCI 32 at +25 deg, 4 beams every 20 ms, and PCI 35
    sharing its N_ID2 at -40 deg) played in real time through the rolling buffer. Every burst set of PCI 32 must
    be followed, at the right bearing, never PCI 35's."""
    import types
    import iq_stream as Q
    import nr_decode as N
    rng = np.random.default_rng(15)
    scs, freq = 30, 3420.48e6
    rate = 256 * scs * 1e3
    sp, lam = 0.04, C_LIGHT / freq
    n = int(rate * 0.2)
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    cp = 18
    kk = np.arange(240) - 120

    def block(p):
        g = np.zeros((4, 240), complex)
        g[0, 56:183] = N.pss_seq(p % 3)
        g[2, 56:183] = N.sss_seq(p // 3, p % 3)
        qp = (rng.choice([-1, 1], (3, 240)) + 1j * rng.choice([-1, 1], (3, 240))) / np.sqrt(2)
        g[1], g[3] = qp[0], qp[1]
        g[2, :48], g[2, 192:] = qp[2, :48], qp[2, 192:]
        sig = []
        for l in range(4):
            spec = np.zeros(256, complex)
            spec[kk % 256] = g[l]
            s_ = np.fft.ifft(spec) * np.sqrt(256)
            sig.append(np.concatenate([s_[-cp:], s_]))
        return np.concatenate(sig)

    truth = {32: 25.0, 35: -40.0}
    for p, ang, amp, off in ((32, truth[32], 0.05, 300), (35, truth[35], 0.06, 300 + int(rate * 0.0011))):
        dphi = 2 * math.pi * sp * math.sin(math.radians(ang)) / lam
        for period in range(0, n, int(rate * 0.02)):
            for beam in range(4):
                pos = period + off + beam * int(rate * 0.00025) - cp
                b = block(p) * amp
                if pos + len(b) <= n:
                    x1[pos:pos + len(b)] += b
                    x2[pos:pos + len(b)] += b * np.exp(1j * dphi)
    raw = Q.from_iq(x1, x2)
    st = Q.ArrayStream(raw, rate, buffer_s=2.0).start()
    args = types.SimpleNamespace(nr_arfcn=628032, pci=32, spacing=sp, cal_phase=0.0, gain=30, buffer=2.0, csv="",
                                 average=4, reacquire=2.0)
    _nr_scs = globals()["_nr_scs_for"]
    globals()["_nr_scs_for"] = lambda f: (30, "n78")
    _orig = globals()["nr_arfcn_to_mhz"]
    globals()["nr_arfcn_to_mhz"] = lambda a: freq / 1e6
    try:
        r = run_nr_stream(args, stream=st, max_s=seconds)
    finally:
        st.close()
        globals()["_nr_scs_for"] = _nr_scs
        globals()["nr_arfcn_to_mhz"] = _orig
    bs = r["bursts"]
    sc = sum(b["cross"] for b in bs) if bs else 0
    br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp))))) \
        if bs else float("nan")
    worst = max(abs(b["bearing"] - 25) for b in bs) if bs else float("nan")
    cover = r["sets"] / max(1.0, r["expect"])
    ok = len(bs) >= 0.8 * 4 * 50 * (seconds - 0.5) and abs(br - 25) < 3 and worst < 10
    print("  5G stream: %d sync blocks in %.0f s (gNB sends 4 x 50/s), bearing %+.1f deg (true +25), worst single "
          "block %.1f deg off, burst sets looked at %.0f%%, found %d / missed %d  %s"
          % (len(bs), seconds, br, worst, 100 * cover, r["counts"]["ok"], r["counts"]["miss"], "ok" if ok else "FAIL"))
    print("\n5G continuous self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def nr_gated_selftest():
    """Two gNBs on one SSB channel sharing N_ID2 (PCI 32 and PCI 35) at different bearings, 4 beams each, noisy.
    The gate must give the target's bearing only, and name its beams."""
    import nr_decode as N
    rng = np.random.default_rng(5)
    ok = True
    for scs, freq in ((30, 3420.48e6), (15, 949.25e6)):
        rate = 256 * scs * 1e3
        sp = 0.04 if scs == 30 else 0.15
        lam = C_LIGHT / freq
        n = int(rate * 0.045)
        x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.5
        x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.5
        cp = 18
        kk = np.arange(240) - 120

        def block(pci):
            g = np.zeros((4, 240), complex)
            g[0, 56:183] = N.pss_seq(pci % 3)
            g[2, 56:183] = N.sss_seq(pci // 3, pci % 3)
            qp = (rng.choice([-1, 1], (3, 240)) + 1j * rng.choice([-1, 1], (3, 240))) / np.sqrt(2)
            g[1], g[3] = qp[0], qp[1]
            g[2, :48], g[2, 192:] = qp[2, :48], qp[2, 192:]
            sig = []
            for l in range(4):
                spec = np.zeros(256, complex)
                spec[kk % 256] = g[l]
                s = np.fft.ifft(spec) * np.sqrt(256)
                sig.append(np.concatenate([s[-cp:], s]))
            return np.concatenate(sig)

        truth = {32: 25.0, 35: -40.0}
        hf = int(rate * 0.005)
        for pci, ang, amp, off in ((32, truth[32], 1.0, 300), (35, truth[35], 1.2, 300 + int(rate * 0.0011))):
            dphi = 2 * math.pi * sp * math.sin(math.radians(ang)) / lam
            for period in range(0, n, int(rate * 0.02)):
                for beam in range(4):
                    pos = period + off + beam * int(rate * 0.00025) - cp
                    blk = block(pci) * amp
                    if pos + len(blk) <= n and hf:
                        x1[pos:pos + len(blk)] += blk
                        x2[pos:pos + len(blk)] += blk * np.exp(1j * dphi)
        leak = 0.8 * np.exp(2j * np.pi * 400 * np.arange(n) / rate)   # LO leakage near DC, same on both antennas
        x1 = x1 + leak
        x2 = x2 + leak
        bs = _nr_ssb_bursts(x1, x2, 32, scs, freq, sp, lam, 0.0)
        if bs:
            sc = sum(b["cross"] for b in bs)
            br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp)))))
        else:
            br = float("nan")
        beams = sorted({b["beam"] for b in bs})
        good = len(bs) >= 6 and abs(br - truth[32]) < 3 and beams == [1, 2, 3, 4]
        ok = ok and good
        print("  %4.0f MHz SSB %d kHz: %d blocks of PCI 32 (PCI 35 at %+.0f deg on the same channel ignored), "
              "beams %s -> bearing %+.1f deg (true %+.0f)  %s" % (freq / 1e6, scs, len(bs), truth[35], beams, br,
                                                                  truth[32], "ok" if good else "FAIL"))
    print("\n5G PCI-gated self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


# ------------------------------------------------------- BSIC-gated 2G GSM DF (bearing to ONE BTS) ------
GSM_SPS = 4
GSM_RS = 1625000.0 / 6                           # 270.833 ksym/s
GSM_FS = GSM_RS * GSM_SPS                        # 1.0833 Msps: exactly 4 samples a symbol
GSM_FRAME = 1250 * GSM_SPS                       # one TDMA frame (8 timeslots x 156.25 symbols) in samples
# SCH extended training sequence (TS 45.002 5.2.5): the same 64 bits in every GSM cell's sync burst
GSM_ETS = np.array([1, 0, 1, 1, 1, 0, 0, 1, 0, 1, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1,
                    0, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 0, 0, 1, 0, 1, 0, 1, 1, 1, 0, 1, 1, 0, 0, 0, 0, 1, 1, 0, 1, 1])
GSM_SCH_THR = 0.55                               # training-sequence match (0..1) needed to try a burst


def gsm_mod(bits, sps=GSM_SPS, bt=0.3):
    """GMSK modulator (TS 45.004, with its differential encoding): bits -> complex baseband. Symbol k occupies
    samples [8 + sps*k, 8 + sps*(k+1)) of the output. Used for the training-sequence template and the self-test."""
    b = np.asarray(bits, int)
    dh = b ^ np.concatenate([[1], b[:-1]])
    a = 1 - 2 * dh
    nrz = np.repeat(a, sps).astype(float)
    t = np.arange(-2 * sps, 2 * sps + 1) / float(sps)
    sig = math.sqrt(math.log(2)) / (2 * math.pi * bt)
    g = np.exp(-t ** 2 / (2 * sig ** 2))
    g /= g.sum()
    f = np.convolve(nrz, g)
    return np.exp(1j * np.cumsum(f) * (math.pi / 2) / sps)


def _gsm_crc10(u):
    """SCH parity (TS 45.003 4.7): g(D) = D^10+D^8+D^6+D^5+D^4+D^2+1, remainder inverted -> 10 bits."""
    reg = list(u) + [0] * 10
    gp = [1, 0, 1, 0, 1, 1, 1, 0, 1, 0, 1]           # D^10 .. D^0
    for i in range(len(u)):
        if reg[i]:
            for j in range(11):
                reg[i + j] ^= gp[j]
    return [1 - r for r in reg[-10:]]


def _gsm_conv(u):
    """Rate-1/2 K=5 code: G0 = 1+D^3+D^4, G1 = 1+D+D^3+D^4."""
    s = [0, 0, 0, 0]
    out = []
    for b in u:
        out += [b ^ s[2] ^ s[3], b ^ s[0] ^ s[2] ^ s[3]]
        s = [b] + s[:3]
    return out


def _gsm_viterbi(soft):
    """Soft Viterbi for the code above. soft: +1 ~ bit 0, -1 ~ bit 1, len 78 -> 39 decoded bits (25 + 10 + 4 tail)."""
    n = len(soft) // 2
    INF = 1e18
    metric = [0.0] + [INF] * 15
    paths = [[] for _ in range(16)]
    for k in range(n):
        r0, r1 = soft[2 * k], soft[2 * k + 1]
        nm = [INF] * 16
        np_ = [None] * 16
        for st in range(16):
            if metric[st] >= INF:
                continue
            s = [(st >> i) & 1 for i in range(4)]
            for b in (0, 1):
                c0 = b ^ s[2] ^ s[3]
                c1 = b ^ s[0] ^ s[2] ^ s[3]
                m = metric[st] - (r0 * (1 - 2 * c0) + r1 * (1 - 2 * c1))
                ns = (b | (s[0] << 1) | (s[1] << 2) | (s[2] << 3))
                if m < nm[ns]:
                    nm[ns] = m
                    np_[ns] = paths[st] + [b]
        metric, paths = nm, [p if p is not None else [] for p in np_]
    return paths[0] if metric[0] < INF else paths[int(np.argmin(metric))]


def gsm_sch_bits(bsic, rfn=0):
    """The 148 bits of an SCH burst for this BSIC (self-test): tail, 39 coded, ETS, 39 coded, tail."""
    u = [(bsic >> k) & 1 for k in range(6)]
    u = [0, 0] + u + [(rfn >> k) & 1 for k in range(17)]
    u = u[:25]
    c = _gsm_conv(u + _gsm_crc10(u) + [0, 0, 0, 0])
    return [0, 0, 0] + c[:39] + list(GSM_ETS) + c[39:] + [0, 0, 0]


def _rev6(v):
    return int("{:06b}".format(v)[::-1], 2)


_GSM_TPL = {}


def _gsm_ets_template():
    if "ets" not in _GSM_TPL:
        w = gsm_mod(GSM_ETS)
        _GSM_TPL["ets"] = w[8:8 + 64 * GSM_SPS]
    return _GSM_TPL["ets"]


def _gsm_decode_sch(x, s):
    """Coherent GMSK detection of the SCH burst starting at sample s (Laurent: symbol k ~ h j^k b_k, the channel h
    fitted on the training sequence) -> (bsic, ok) or None."""
    best = None
    b_ets = 1 - 2 * GSM_ETS
    for c in range(-3, 4):
        for rot in (1j, -1j):
            idx = s + GSM_SPS * np.arange(148) + 2 + c + 8 - 8
            if idx[0] < 0 or idx[-1] >= len(x):
                continue
            r = x[idx] * rot ** (-np.arange(148))
            h = np.vdot(b_ets, r[42:106]) / 64.0
            fit = abs(h)
            if best is None or fit > best[0]:
                best = (fit, r, h)
    if best is None or best[0] == 0:
        return None
    _, r, h = best
    soft = np.real(r * np.conj(h)) / (abs(h) ** 2)
    if np.mean(np.sign(soft[42:106]) == np.sign(1 - 2 * GSM_ETS)) < 0.8:
        return None
    coded = np.concatenate([soft[3:42], soft[106:145]])
    u = _gsm_viterbi(list(np.clip(coded, -2, 2)))
    data, par = u[:25], u[25:35]
    crc = _gsm_crc10(data)
    if par != crc and par != crc[::-1]:
        return None
    return sum(data[k + 2] << k for k in range(6))


def _gsm_cfo(y, fs=GSM_FS):
    """Frequency error of the capture, measured on the cell's FCCH bursts (a pure tone a quarter of the symbol rate
    off the carrier: the burst GSM sends exactly so phones can lock their frequency). Our radio's clock is ~1-2 ppm
    out, i.e. 1-4 kHz at 900/1800 MHz - enough to smear a 546 us sync burst past decoding, so it is measured on
    every capture and removed first. Lag-one-symbol products of a tone all point the same way (|mean| ~ 1); GMSK
    data turns +-90 deg every symbol and averages out. -> Hz (0.0 if no FCCH heard)."""
    d, L = GSM_SPS, 120 * GSM_SPS
    v = y[d:] * np.conj(y[:-d])
    if len(v) < 4 * L:
        return 0.0
    # band-limited noise is itself correlated one symbol apart (real, positive), which would pull the tone's angle
    # towards 0 and under-read the error: take the capture-wide average (noise + data, no tone) off first
    v = v - np.mean(v)
    cv = np.concatenate([[0], np.cumsum(v)])
    ce = np.concatenate([[0], np.cumsum(np.abs(v))])
    num = np.abs(cv[L:] - cv[:-L])
    den = ce[L:] - ce[:-L] + 1e-30
    m = num / den
    m[den < 2.0 * float(np.median(den))] = 0.0      # a tone must stand well above the channel's typical level
    est, w = [], []
    i = 0
    n = len(m)
    while True:
        cand = np.nonzero(m[i:] > 0.8)[0]
        if not len(cand):
            break
        a = i + int(cand[0])
        b = min(n, a + 2 * L)
        k = a + int(np.argmax(m[a:b]))
        ang = np.angle(cv[k + L] - cv[k])           # pi/2 + 2 pi cfo d / fs  (or -pi/2 if I/Q are swapped)
        dev = ang - math.pi / 2 if ang > 0 else ang + math.pi / 2
        est.append(dev * fs / (2 * math.pi * d))
        w.append(num[k])
        i = k + GSM_FRAME
        if i >= n:
            break
    if not est:
        return 0.0
    order = np.argsort(w)[::-1][:5]                 # the strongest FCCHs (the target is usually among them)
    return float(np.median([est[j] for j in order]))


def _gsm_bursts(x1, x2, bsic, spacing, lam, cal_phase, thr=GSM_SCH_THR):
    """Every SCH burst (and the FCCH burst one frame before it) of THIS BSIC in a two-antenna capture, with its own
    bearing. Bursts of other BSICs (another BTS on the same ARFCN) are listed in `others` and never used."""
    tpl = _gsm_ets_template()
    nt = len(tpl)
    # the radio's DC / LO leakage sits exactly on the carrier and is the SAME on both antennas (one shared LO), so
    # on a weak cell it drags the bearing towards 0 deg: remove each antenna's mean first
    xs = [_channel_only(x - np.mean(x), GSM_FS, 110e3) for x in (x1, x2)]
    n = len(xs[0])
    xs0 = xs
    fcch_cfo = _gsm_cfo(xs[0] + xs[1])

    def search(cfo):
        xs = xs0
        if cfo:
            rot = np.exp(-2j * np.pi * cfo * np.arange(n) / GSM_FS)   # same rotation on both: the bearing is unchanged
            xs = [x * rot for x in xs]
        T = np.conj(np.fft.fft(tpl, n))
        corr = np.zeros(n)
        energy = np.zeros(n)
        for x in xs:
            corr += np.abs(np.fft.ifft(np.fft.fft(x) * T)) ** 2
            e = np.abs(x) ** 2
            cs = np.concatenate([[0], np.cumsum(np.concatenate([e, e[:nt]]))])
            energy += cs[nt:nt + n] - cs[:n]
        rho = corr / (energy * float(np.vdot(tpl, tpl).real) + 1e-30)
        cand = np.nonzero(rho > thr)[0]
        order = cand[np.argsort(rho[cand])[::-1]]
        peaks = []
        for i in order:
            if all(abs(int(i) - j) > 100 * GSM_SPS for j in peaks):     # bursts are >= one timeslot (156 sym) apart
                peaks.append(int(i))
        out, others = [], {}
        for p in sorted(peaks):
            s = p - 42 * GSM_SPS                          # burst start: the training sequence is bits 42..105
            if s < 0 or s + 148 * GSM_SPS > n:
                continue
            got = None
            for x in (xs[0] + xs[1], xs[0], xs[1]):
                got = _gsm_decode_sch(x, s)
                if got is not None:
                    break
            if got is None:
                continue
            if got != bsic and _rev6(got) != bsic:
                others[got] = others.get(got, 0) + 1
                continue
            for kind, st in (("SCH", s), ("FCCH", s - GSM_FRAME)):
                if st < 0:
                    continue
                a, b = xs[0][st:st + 148 * GSM_SPS], xs[1][st:st + 148 * GSM_SPS]
                if kind == "FCCH":
                    # the frequency-correction burst is a pure tone 67.7 kHz above the carrier: check it is there
                    # (either sign: a radio with I/Q swapped sees it below the carrier)
                    tone = np.exp(2j * np.pi * (GSM_RS / 4) * np.arange(len(a)) / GSM_FS)
                    ab = a + b
                    den = np.linalg.norm(ab) * np.sqrt(len(a)) + 1e-30
                    if max(abs(np.vdot(tone, ab)), abs(np.vdot(np.conj(tone), ab))) / den < 0.6:
                        continue
                cross = complex(np.vdot(a, b))
                p1, p2 = float(np.vdot(a, a).real), float(np.vdot(b, b).real)
                dphi = math.atan2(cross.imag, cross.real) - cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
                out.append({"t": st, "kind": kind, "bearing": br, "dphi": dphi, "cross": cross, "p1": p1, "p2": p2,
                            "coh": abs(cross) / ((p1 * p2) ** 0.5 + 1e-30),
                            "snr": 10 * math.log10(max(rho[p] / max(1e-3, 1 - rho[p]), 1e-3))})
        return out, others

    # first try the frequency error measured from the FCCH tones; if no burst of THIS cell decodes (weak cell whose
    # FCCH was not picked up, or a bigger clock error), search the frequency error in 1 kHz steps out to +-6 kHz
    # (a 1-2 ppm radio clock is 2-4 kHz off at 1800 MHz) and keep the first offset that decodes this BSIC
    # the radio's clock error hardly drifts, so the offset that worked last time is tried next, and the full
    # search (about 4 s) only runs on the first reading and then every 4th miss in a row
    good = _GSM_TPL.get("cfo_good")
    tries = [fcch_cfo] + ([good] if good is not None and abs(good - fcch_cfo) > 300 else [])
    misses = _GSM_TPL.get("misses", 0)
    if good is None or misses % 4 == 3:
        grid = {round(c + k * 1000.0) for c in (fcch_cfo, 0.0) for k in range(-6, 7)}
        tries += sorted((f for f in grid if abs(f) <= 7000 and all(abs(f - t) > 300 for t in tries)),
                        key=lambda f: abs(f - fcch_cfo))
    seen = {}
    for i, cfo in enumerate(tries):
        out, others = search(cfo)
        for k, v in others.items():
            seen[k] = max(seen.get(k, 0), v)
        if out:
            break
    _GSM_TPL["cfo"] = cfo if out else fcch_cfo
    _GSM_TPL["misses"] = 0 if out else misses + 1
    if out:
        _GSM_TPL["cfo_good"] = cfo
    _GSM_TPL["cfo_src"] = ("FCCH" if i == 0 else "search") if out else "FCCH"
    others = seen
    out.sort(key=lambda d: d["t"])
    _gsm_instances(out)
    return out, others


def _gsm_instances(bursts):
    """Same BSIC at two different frame timings = two transmitters claiming to be this cell (a possible fake BTS).
    The strongest timing is the cell; another one is named sync#2."""
    sch = [b for b in bursts if b["kind"] == "SCH"]
    if not sch:
        return
    groups = []
    for b in sch:
        ph = b["t"] % GSM_FRAME
        for g in groups:
            if min(abs(ph - g[0]), GSM_FRAME - abs(ph - g[0])) < 3 * GSM_SPS:
                g[1].append(b)
                break
        else:
            groups.append([ph, [b]])
    groups.sort(key=lambda g: -sum(x["p1"] + x["p2"] for x in g[1]))
    for k, g in enumerate(groups):
        for b in bursts:
            ph = b["t"] % GSM_FRAME
            if min(abs(ph - g[0]), GSM_FRAME - abs(ph - g[0])) < 3 * GSM_SPS:
                b["inst"] = k + 1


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


def run_gsm_gated(args):
    """BSIC-gated 2G DF: a bearing to ONE BTS (by BSIC) on its BCCH ARFCN, from its own sync (SCH) and frequency
    correction (FCCH) bursts only - and two BTSs with the same BSIC at different timings flagged."""
    freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    bsic = args.bsic
    _apply_cal(args, "gsm:%d" % args.arfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    label = "GSM ARFCN %d BSIC %d" % (args.arfcn, bsic)
    C.info("BSIC-gated 2G DF: bearing to %s (%.1f MHz) from its own SCH + FCCH bursts only. Ctrl-C to stop."
           % (label, freq_mhz))
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    from collections import deque
    hist = deque(maxlen=max(1, args.average))
    secs = max(args.secs, 0.25)                      # SCH comes 5 times a 235 ms multiframe: catch at least 4
    timing = getattr(args, "timing", False)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    try:
        while True:
            t_cap = time.perf_counter()
            raw = L.capture_raw(freq_hz, GSM_FS, secs, args.gain, True, args.gain)
            t_cap = time.perf_counter() - t_cap
            t_first = L.CAPTURE_T[0]
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0).astype(np.complex128)
            x2 = L._to_iq(raw, 2).astype(np.complex128)
            stats["readings"] += 1
            t_bear = time.perf_counter()
            bs, others = _gsm_bursts(x1, x2, bsic, args.spacing, lam, args.cal_phase)
            C.clear_status()
            main = [b for b in bs if b.get("inst", 1) == 1]
            if not main:
                stats["notseen"] += 1
                hist.clear()
                seen = ", ".join("BSIC %d" % k for k in sorted(others)) or "no sync burst decoded"
                C.status("  %s  %s: not seen (on this ARFCN: %s; freq error %+.0f Hz from FCCH, searched +-6 kHz)"
                         % (C.now_stamp(), label, seen, _GSM_TPL.get("cfo", 0.0)))
            else:
                stats["acquired"] = max(stats["acquired"], 1)
                hist.append((sum(b["cross"] for b in main), sum(b["p1"] for b in main), sum(b["p2"] for b in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                jit = math.degrees((max(0.0, -2.0 * math.log(max(abs(sc) / mags, 1e-6)))) ** 0.5)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                nsch = sum(1 for b in main if b["kind"] == "SCH")
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d SCH + %d FCCH bursts, freq error %+.0f Hz%s]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, nsch,
                         len(main) - nsch, _GSM_TPL.get("cfo", 0.0),
                         " by search" if _GSM_TPL.get("cfo_src") == "search" else "",
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                if any(b.get("inst", 1) > 1 for b in bs):
                    stats["clone"] += 1
                    C.warn("  BSIC %d heard at TWO different frame timings on ARFCN %d - two transmitters claiming "
                           "to be this cell (possible fake BTS)" % (bsic, args.arfcn))
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
            try:
                _write_gsm_bursts(bursts_fh, args.arfcn, bsic, bs, t_first)
            except Exception as e:                   # noqa: BLE001
                C.warn("  could not write the per-burst rows: %s" % e)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + acquire 0 ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)" % (t_cap * 1e3, t_bear * 1e3, (t_cap + t_bear) * 1e3,
                                                        secs * 1e3, GSM_FS / 1e6))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        _print_stats(stats)
    finally:
        C.ignore_ctrl_c()
        if bursts_fh is not None:
            bursts_fh.close()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0


def _gsm_one_burst(a, b, kind, spacing, lam, cal_phase):
    """Bearing of one SCH/FCCH burst (a, b = the two antennas' samples of that burst) -> dict or None (an FCCH
    window that does not hold the tone)."""
    if kind == "FCCH":
        tone = np.exp(2j * np.pi * (GSM_RS / 4) * np.arange(len(a)) / GSM_FS)
        ab = a + b
        den = np.linalg.norm(ab) * np.sqrt(len(a)) + 1e-30
        if max(abs(np.vdot(tone, ab)), abs(np.vdot(np.conj(tone), ab))) / den < 0.6:
            return None
    cross = complex(np.vdot(a, b))
    p1, p2 = float(np.vdot(a, a).real), float(np.vdot(b, b).real)
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
    return {"kind": kind, "bearing": br, "dphi": dphi, "cross": cross, "p1": p1, "p2": p2,
            "coh": abs(cross) / ((p1 * p2) ** 0.5 + 1e-30)}


class _GsmTracker(object):
    """Follows ONE BTS's sync bursts through a continuous stream once it has been found. A cell's SCH comes on
    frames 1, 11, 21, 31, 41 of every 51-frame multiframe (gaps of 10, 10, 10, 10, 11 frames) with its FCCH one
    frame before each, so after one SCH is found every later one is known to the sample: only those ~1.1 ms
    windows are read (about 2% of the air), each SCH is decoded again (~1 ms) to check it is still this BSIC,
    and both bursts give a bearing."""

    M = 24 * GSM_SPS                                 # search +-24 symbols around the predicted position
    PAD = 64 * GSM_SPS                               # extra samples each side for the channel filter

    def __init__(self, bsic, cfo, dc, spacing, lam, cal_phase):
        self.bsic, self.cfo, self.dc = bsic, cfo, dc
        self.spacing, self.lam, self.cal_phase = spacing, lam, cal_phase
        self.last = None                             # absolute index of the last SCH found
        self.phase = None                            # which of the 5 SCHs of the multiframe it was (0..4)
        self.misses = 0
        self.tpl = _gsm_ets_template()

    def start(self, sch_abs_list):
        """Seed from the acquisition: the SCH positions (absolute) of this cell, in time order."""
        self.last = sch_abs_list[-1]
        self.phase = None
        for p, q in zip(sch_abs_list[:-1], sch_abs_list[1:]):
            gap = int(round((q - p) / GSM_FRAME))
            if gap == 11:                            # the SCH after the 11-frame gap is the first of the multiframe
                k = 0
                for r in sch_abs_list[sch_abs_list.index(q) + 1:]:
                    k += 1
                self.phase = k % 5
        self.misses = 0

    def next_gaps(self):
        if self.phase is None:
            return (10, 11)
        return (11,) if self.phase == 4 else (10,)

    def need_until(self):
        """The ring must hold samples up to here before the next SCH can be looked at."""
        return self.last + 11 * GSM_FRAME + 148 * GSM_SPS + self.M + self.PAD

    def _window(self, ring, a, b):
        raw = ring.read(a, b)
        if raw is None:
            return None
        x1 = (raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0 - self.dc[0]
        x2 = (raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0 - self.dc[1]
        rot = np.exp(-2j * np.pi * self.cfo * (np.arange(b - a)) / GSM_FS)
        return [_channel_only(x, GSM_FS, 110e3) * rot for x in (x1, x2)]

    def step(self, ring):
        """Look at the next predicted SCH (and its FCCH). -> (status, bursts with absolute "t"), status one of
        'ok' (decoded as this BSIC), 'timing' (training sequence found where it must be but the BSIC did not
        decode - kept: the timing alone says it is this cell), 'other' (another BSIC is there now), 'miss',
        'lost' (fell out of the buffer)."""
        for gap in self.next_gaps():
            p = self.last + gap * GSM_FRAME                       # predicted SCH start
            a = p - GSM_FRAME - self.PAD                          # from the FCCH one frame before
            b = p + 148 * GSM_SPS + self.M + self.PAD
            xs = self._window(ring, a, b)
            if xs is None:
                return "lost", []
            s0 = p - a                                            # predicted SCH start inside the window
            lo, hi = s0 + 42 * GSM_SPS - self.M, s0 + 42 * GSM_SPS + self.M
            nt = len(self.tpl)
            best, bi = -1.0, None
            e_t = float(np.vdot(self.tpl, self.tpl).real)
            for i in range(lo, hi + 1):
                c = 0.0
                e = 0.0
                for x in xs:
                    seg = x[i:i + nt]
                    c += abs(np.vdot(self.tpl, seg)) ** 2
                    e += float(np.vdot(seg, seg).real)
                rho = c / (e * e_t + 1e-30)
                if rho > best:
                    best, bi = rho, i
            if best < GSM_SCH_THR * 0.8:
                continue
            s = bi - 42 * GSM_SPS
            got = None
            for x in (xs[0] + xs[1], xs[0], xs[1]):
                got = _gsm_decode_sch(x, s)
                if got is not None:
                    break
            if got is not None and got != self.bsic and _rev6(got) != self.bsic:
                return "other", []
            status = "ok" if got is not None else "timing"
            if status == "timing" and best < GSM_SCH_THR:
                continue
            out = []
            for kind, st in (("SCH", s), ("FCCH", s - GSM_FRAME)):
                if st < 0:
                    continue
                r = _gsm_one_burst(xs[0][st:st + 148 * GSM_SPS], xs[1][st:st + 148 * GSM_SPS], kind,
                                   self.spacing, self.lam, self.cal_phase)
                if r:
                    r["t"] = a + st
                    r["snr"] = 10 * math.log10(max(best / max(1e-3, 1 - best), 1e-3))
                    r["inst"] = 1
                    r["how"] = status
                    out.append(r)
            self.last = a + s
            if self.phase is not None:
                self.phase = (self.phase + 1) % 5
            elif gap == 11:
                self.phase = 0
            self.misses = 0
            return status, out
        # nothing where it should be: step on by the most likely gap and keep following for a while
        self.last += self.next_gaps()[0] * GSM_FRAME
        if self.phase is not None:
            self.phase = (self.phase + 1) % 5
        self.misses += 1
        return "miss", []


def run_gsm_stream(args, stream=None, max_s=None):
    """Continuous BSIC-gated 2G DF. The radio never stops: it streams both antennas into a rolling buffer
    (--buffer s). The cell is found once in the newest 0.3 s (the full search, ~0.5 s of CPU), then FOLLOWED:
    every later SCH (and the FCCH before it) is at a known sample, so only those windows are read, decoded and
    turned into a bearing - every sync burst of the cell, not 1 in 3. It searches again when the cell is lost
    (5 misses in a row), when another BSIC shows up where it should be, and every --reacquire s anyway (that
    full search is what spots a second transmitter with the same BSIC at another timing).
    Returns None if the stream cannot start (the caller falls back to record-decode-repeat)."""
    import iq_stream as Q
    from collections import deque
    freq_mhz = gsm_arfcn_to_mhz(args.arfcn)
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    bsic = args.bsic
    if stream is None:
        _apply_cal(args, "gsm:%d" % args.arfcn)
    label = "GSM ARFCN %d BSIC %d" % (args.arfcn, bsic)
    own = stream is None
    if own:
        try:
            stream = Q.open_stream(freq_hz, GSM_FS, args.gain, args.gain, buffer_s=args.buffer)
        except Exception as e:                       # noqa: BLE001
            C.warn("continuous stream could not start: %s" % e)
            return None
    ring, rate = stream.ring, GSM_FS
    C.info("BSIC-gated 2G DF (continuous): bearing to %s (%.1f MHz) from every one of its SCH + FCCH bursts. "
           "Ctrl-C to stop." % (label, freq_mhz))
    C.info("  streaming %.2f Msps x 2 antennas into a %.1f s buffer; found once, then followed burst by burst"
           % (rate / 1e6, stream.buffer_s))
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    hist = deque(maxlen=max(1, args.average))
    report_s = 0.5
    reacq_s = float(getattr(args, "reacquire", 10.0) or 10.0)
    acq_n = int(0.3 * rate)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    trk = None
    last_acq = 0.0
    start_head = ring.head
    pending = []                                     # bursts since the last report
    delays, proc_ms = deque(maxlen=200), deque(maxlen=200)
    slots_seen, skipped = 0, 0
    counts = {"ok": 0, "timing": 0, "miss": 0, "other": 0, "lost": 0}
    acq_ms = 0.0
    t_report = t_stat = time.time()
    t_end = None if max_s is None else time.time() + max_s
    total_bursts = 0
    all_bursts = [] if max_s is not None else None
    try:
        while t_end is None or time.time() < t_end:
            if stream.error:
                C.warn("stream stopped: %s" % stream.error)
                break
            busy = False
            if trk is None or time.time() - last_acq >= reacq_s:
                if ring.head - start_head < acq_n:
                    time.sleep(0.01)
                    continue
                a = ring.head - acq_n
                raw = ring.read(a, a + acq_n)
                if raw is None:
                    continue
                t_a = time.perf_counter()
                x1 = (raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0
                x2 = (raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0
                dc = (np.mean(x1), np.mean(x2))
                bs, others = _gsm_bursts(x1, x2, bsic, args.spacing, lam, args.cal_phase)
                acq_ms = (time.perf_counter() - t_a) * 1e3
                last_acq = time.time()
                busy = True
                main = [b for b in bs if b.get("inst", 1) == 1]
                if any(b.get("inst", 1) > 1 for b in bs):
                    stats["clone"] += 1
                    C.warn("  BSIC %d heard at TWO different frame timings on ARFCN %d - two transmitters claiming "
                           "to be this cell (possible fake BTS)" % (bsic, args.arfcn))
                sch = sorted(a + b["t"] for b in main if b["kind"] == "SCH")
                if not sch:
                    stats["notseen"] += 1
                    trk = None
                    seen = ", ".join("BSIC %d" % k for k in sorted(others)) or "no sync burst decoded"
                    C.status("  %s  %s: not seen (on this ARFCN: %s; freq error %+.0f Hz from FCCH, searched +-6 kHz)"
                             % (C.now_stamp(), label, seen, _GSM_TPL.get("cfo", 0.0)))
                    continue
                if trk is None:
                    C.clear_status()
                    C.info("  %s  found %s: %d SCH in %.0f ms of air, freq error %+.0f Hz - following it"
                           % (C.now_stamp(), label, len(sch), acq_n / rate * 1e3, _GSM_TPL.get("cfo", 0.0)))
                stats["acquired"] += 1
                d = (sch[-1] - trk.last) % GSM_FRAME if trk is not None else None
                if trk is None or min(d, GSM_FRAME - d) > 8 * GSM_SPS:
                    trk = _GsmTracker(bsic, _GSM_TPL.get("cfo", 0.0), dc, args.spacing, lam, args.cal_phase)
                    trk.start(sch)
                    for b in bs:                     # the acquisition's own bursts count too
                        b = dict(b, t=a + b["t"], how="search")
                        if b.get("inst", 1) == 1:
                            pending.append(b)
                else:
                    trk.cfo, trk.dc = _GSM_TPL.get("cfo", trk.cfo), dc
            if trk is not None and ring.head >= trk.need_until():
                t_p = time.perf_counter()
                st, out = trk.step(ring)
                proc_ms.append((time.perf_counter() - t_p) * 1e3)
                busy = True
                counts[st] = counts.get(st, 0) + 1
                if st == "lost":
                    skipped += 1
                    trk = None                       # fell behind the buffer: search again on the newest air
                    continue
                slots_seen += 1
                if st in ("other",) or trk.misses >= 5:
                    stats["notseen"] += 1
                    C.status("  %s  %s: lost (%s) - searching again" % (C.now_stamp(), label,
                                                                       "another BSIC is there now" if st == "other"
                                                                       else "5 sync bursts missed"))
                    trk = None
                    continue
                now = time.time()
                for b in out:
                    delays.append((now - stream.time_of(b["t"])) * 1e3)
                pending.extend(out)
            now = time.time()
            if now - t_report >= report_s and pending:
                t_report = now
                main = pending
                pending = []
                total_bursts += len(main)
                if all_bursts is not None:
                    all_bursts.extend(main)
                stats["readings"] += 1
                hist.append((sum(b["cross"] for b in main), sum(b["p1"] for b in main), sum(b["p2"] for b in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                jit = math.degrees((max(0.0, -2.0 * math.log(max(abs(sc) / mags, 1e-6)))) ** 0.5)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                nsch = sum(1 for b in main if b["kind"] == "SCH")
                C.clear_status()
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d SCH + %d FCCH bursts, freq error %+.0f Hz]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, nsch,
                         len(main) - nsch, trk.cfo if trk else _GSM_TPL.get("cfo", 0.0),
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
                if bursts_fh is not None:
                    try:
                        base = min(b["t"] for b in main)
                        _write_gsm_bursts(bursts_fh, args.arfcn, bsic,
                                          [dict(b, t=b["t"] - base) for b in main], stream.time_of(base),
                                          mode="stream")
                    except Exception as e:           # noqa: BLE001
                        C.warn("  could not write the per-burst rows: %s" % e)
            if now - t_stat >= 1.0:
                t_stat = now
                total = max(1, ring.head - start_head)
                expect = total / (51.0 * GSM_FRAME) * 5          # the cell's SCH slots that went by
                behind = ring.head - (trk.need_until() if trk else ring.head)
                dl = sorted(delays) or [float("nan")]
                pm = sorted(proc_ms) or [float("nan")]
                C.info("  stream: %.2f Msps  buffer %.1f s  behind %.0f ms  analysed %.0f%% of air time  "
                       "skipped %.1f s  gaps %d (%.0f ms)  block %.0f ms decoded in %.1f ms x 1 workers  "
                       "bursts %d  delay med %.0f ms  sync ok %d / by timing %d / missed %d  search %.0f ms"
                       % (rate / 1e6, stream.buffer_s, max(0, behind) / rate * 1e3,
                          min(100.0, 100.0 * slots_seen / max(1.0, expect)), skipped * 10 * GSM_FRAME / rate,
                          stream.overruns, stream.gap_samples / rate * 1e3, 10 * GSM_FRAME / rate * 1e3,
                          pm[len(pm) // 2], total_bursts, dl[len(dl) // 2], counts["ok"], counts["timing"],
                          counts["miss"], acq_ms))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
            if not busy:
                time.sleep(0.003)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    finally:
        _print_stats(stats)
        if own:
            C.ignore_ctrl_c()
            stream.close()
        if bursts_fh is not None:
            bursts_fh.close()
        if csv:
            csv.close()
    if all_bursts is not None:
        return {"bursts": all_bursts, "counts": counts, "slots": slots_seen,
                "expect": (ring.head - start_head) / (51.0 * GSM_FRAME) * 5, "clone": stats["clone"]}
    return 0


def gsm_gated_selftest():
    """Two BTSs on one ARFCN (BSIC 52 and BSIC 18) at different bearings and timings, noisy, with a frequency
    error: the gate must decode both BSICs, use only BSIC 52's SCH + FCCH bursts and give its bearing."""
    rng = np.random.default_rng(3)
    freq = 935.2e6
    lam = C_LIGHT / freq
    sp = 0.15
    n = int(GSM_FS * 0.25)
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.15
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.15
    truth = {52: 30.0, 18: -45.0}
    for bsic, off, amp in ((52, 700, 1.0), (18, 700 + 3 * 625, 0.9)):
        dphi = 2 * math.pi * sp * math.sin(math.radians(truth[bsic])) / lam
        fn = 0
        while True:
            # 51-multiframe: FCCH in frames 0,10,20,30,40 and SCH in the frame after each
            for f0 in (0, 10, 20, 30, 40):
                for kind, fr in (("F", f0), ("S", f0 + 1)):
                    pos = off + (fn + fr) * GSM_FRAME
                    bits = [0] * 148 if kind == "F" else gsm_sch_bits(bsic, rfn=fn // 51)
                    w = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * amp * np.exp(2j * np.pi * rng.random())
                    if pos + len(w) < n:
                        cfo = np.exp(2j * np.pi * 800 * (pos + np.arange(len(w))) / GSM_FS)
                        x1[pos:pos + len(w)] += w * cfo
                        x2[pos:pos + len(w)] += w * cfo * np.exp(1j * dphi)
            fn += 51
            if off + fn * GSM_FRAME > n:
                break
    bs, others = _gsm_bursts(x1, x2, 52, sp, lam, 0.0)
    sc = sum(b["cross"] for b in bs) if bs else 0
    br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp))))) \
        if bs else float("nan")
    nsch = sum(1 for b in bs if b["kind"] == "SCH")
    nf = len(bs) - nsch
    ok = nsch >= 4 and nf >= 3 and abs(br - truth[52]) < 3 and 18 in others
    print("  ARFCN 13: BSIC 52 -> %d SCH + %d FCCH bursts, bearing %+.1f deg (true %+.0f); other BSICs on the "
          "channel ignored: %s  %s" % (nsch, nf, br, truth[52], dict(others), "ok" if ok else "FAIL"))
    # DCS 1800 with a 3.5 kHz radio frequency error and LO leakage on the carrier (same on both antennas)
    rng = np.random.default_rng(11)
    freq2 = 1832.4e6
    lam2 = C_LIGHT / freq2
    sp2 = 0.08
    y1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    y2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    dphi2 = 2 * math.pi * sp2 * math.sin(math.radians(-35)) / lam2
    for fn in (0, 51, 102):
        for f0 in (0, 10, 20, 30, 40):
            for kind, fr in (("F", f0), ("S", f0 + 1)):
                pos = 900 + (fn + fr) * GSM_FRAME
                bits = [0] * 148 if kind == "F" else gsm_sch_bits(26, rfn=fn // 51)
                w = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * 0.6
                if pos + len(w) < n:
                    y1[pos:pos + len(w)] += w
                    y2[pos:pos + len(w)] += w * np.exp(1j * dphi2)
    rot = np.exp(2j * np.pi * 3500 * np.arange(n) / GSM_FS)
    y1, y2 = y1 * rot + 0.4, y2 * rot + 0.4
    bs2, _o = _gsm_bursts(y1, y2, 26, sp2, lam2, 0.0)
    sc2 = sum(b["cross"] for b in bs2) if bs2 else 0
    br2 = math.degrees(math.asin(max(-1, min(1, math.atan2(sc2.imag, sc2.real) * lam2 / (2 * math.pi * sp2))))) \
        if bs2 else float("nan")
    ok2 = len(bs2) >= 6 and abs(br2 + 35) < 4 and abs(_GSM_TPL.get("cfo", 0) - 3500) < 500
    ok = ok and ok2
    print("  ARFCN 648 (1800 MHz), radio 3.5 kHz off + LO leak: %d bursts, freq error measured %+.0f Hz, bearing "
          "%+.1f deg (true -35)  %s" % (len(bs2), _GSM_TPL.get("cfo", 0), br2, "ok" if ok2 else "FAIL"))
    # weak 1800 MHz cell whose FCCH is not usable (only its SCH bursts get through) and a 4.2 kHz radio error:
    # the frequency error must be found by searching, not from the FCCH
    rng = np.random.default_rng(12)
    z1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    z2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.3
    dphi3 = 2 * math.pi * sp2 * math.sin(math.radians(20)) / lam2
    for fn in (0, 51, 102):
        for f0 in (0, 10, 20, 30, 40):
            pos = 900 + (fn + f0 + 1) * GSM_FRAME
            w = gsm_mod(gsm_sch_bits(13, rfn=fn // 51))[8:8 + 148 * GSM_SPS] * 0.5
            if pos + len(w) < n:
                z1[pos:pos + len(w)] += w
                z2[pos:pos + len(w)] += w * np.exp(1j * dphi3)
    rot = np.exp(2j * np.pi * 4200 * np.arange(n) / GSM_FS)
    z1, z2 = z1 * rot + 0.4, z2 * rot + 0.4
    _GSM_TPL.pop("cfo_good", None)
    _GSM_TPL["misses"] = 0
    bs3, _o = _gsm_bursts(z1, z2, 13, sp2, lam2, 0.0)
    sc3 = sum(b["cross"] for b in bs3) if bs3 else 0
    br3 = math.degrees(math.asin(max(-1, min(1, math.atan2(sc3.imag, sc3.real) * lam2 / (2 * math.pi * sp2))))) \
        if bs3 else float("nan")
    ok3 = len(bs3) >= 4 and abs(br3 - 20) < 4 and abs(_GSM_TPL.get("cfo", 0) - 4200) < 700
    ok = ok and ok3
    print("  ARFCN 650 (1800 MHz), no FCCH + radio 4.2 kHz off: %d bursts, freq error found %+.0f Hz (%s), "
          "bearing %+.1f deg (true +20)  %s" % (len(bs3), _GSM_TPL.get("cfo", 0), _GSM_TPL.get("cfo_src"), br3,
                                                 "ok" if ok3 else "FAIL"))
    print("\n2G BSIC-gated self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def gsm_stream_selftest(seconds=5.0):
    """Continuous 2G DF without a radio: 4 multiframes of simulated air (BSIC 52 at +30 deg and BSIC 18 at -45 deg
    on the same ARFCN, noise, 800 Hz radio error) played in real time through the rolling buffer. The tracker must
    find BSIC 52 once, then follow nearly every one of its SCH/FCCH bursts, at the right bearing, never BSIC 18's."""
    import types
    import iq_stream as Q
    rng = np.random.default_rng(21)
    freq = 935.2e6
    lam = C_LIGHT / freq
    sp = 0.15
    n = 4 * 51 * GSM_FRAME
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.02
    truth = {52: 30.0, 18: -45.0}
    t = np.arange(n)
    for bsic, off, amp in ((52, 700, 0.12), (18, 700 + 3 * 625, 0.10)):
        dphi = 2 * math.pi * sp * math.sin(math.radians(truth[bsic])) / lam
        for mf in range(4):
            for f0 in (0, 10, 20, 30, 40):
                for kind, fr in (("F", f0), ("S", f0 + 1)):
                    pos = off + (mf * 51 + fr) * GSM_FRAME
                    bits = [0] * 148 if kind == "F" else gsm_sch_bits(bsic, rfn=mf)
                    w = gsm_mod(bits)[8:8 + 148 * GSM_SPS] * amp * np.exp(2j * np.pi * rng.random())
                    if pos + len(w) < n:
                        x1[pos:pos + len(w)] += w
                        x2[pos:pos + len(w)] += w * np.exp(1j * dphi)
    rot = np.exp(2j * np.pi * 800 * t / GSM_FS)
    raw = Q.from_iq(x1 * rot * 0.5, x2 * rot * 0.5)
    st = Q.ArrayStream(raw, GSM_FS, buffer_s=2.0).start()
    args = types.SimpleNamespace(arfcn=13, bsic=52, spacing=sp, cal_phase=0.0, gain=30, buffer=2.0, csv="",
                                 average=4, reacquire=2.0)
    _GSM_TPL.pop("cfo_good", None)
    _GSM_TPL["misses"] = 0
    try:
        r = run_gsm_stream(args, stream=st, max_s=seconds)
    finally:
        st.close()
    bs = r["bursts"]
    nsch = sum(1 for b in bs if b["kind"] == "SCH")
    sc = sum(b["cross"] for b in bs) if bs else 0
    br = math.degrees(math.asin(max(-1, min(1, math.atan2(sc.imag, sc.real) * lam / (2 * math.pi * sp))))) \
        if bs else float("nan")
    per = [b["bearing"] for b in bs]
    worst = max(abs(x - 30) for x in per) if per else float("nan")
    cover = r["slots"] / max(1.0, r["expect"])
    ok = nsch >= 0.8 * 21.3 * (seconds - 1) and abs(br - 30) < 3 and worst < 10 and r["clone"] == 0 \
        and r["counts"]["other"] == 0
    print("  2G stream: %d SCH + %d FCCH bursts in %.0f s (cell sends ~21 SCH/s), bearing %+.1f deg (true +30), "
          "worst single burst %.1f deg off, sync slots looked at %.0f%%, decoded %d / by timing %d / missed %d  %s"
          % (nsch, len(bs) - nsch, seconds, br, worst, 100 * cover, r["counts"]["ok"], r["counts"]["timing"],
             r["counts"]["miss"], "ok" if ok else "FAIL"))
    print("\n2G continuous self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def cell_gated_selftest():
    """Two towers on the SAME EARFCN and SAME PCI (a clone) at different timings and bearings. The gate must
    report two instances at the two angles - the fake-cell giveaway."""
    import lte_sync as S
    rng = np.random.default_rng(9)
    pci = 21
    freq = 806e6
    sp = 0.18
    lam = C_LIGHT / freq
    angA, angB = 22.0, -34.0
    dphiA = 2 * math.pi * sp * math.sin(math.radians(angA)) / lam
    dphiB = 2 * math.pi * sp * math.sin(math.radians(angB)) / lam
    P = S._PERIOD
    nper = 40
    n = nper * P
    blk = S.synthesize_pair(pci, 0, 2 * S.SYMBOL + S.CP).astype(np.complex128)
    lb = len(blk)
    nv = 0.05
    x1 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex128) * nv
    x2 = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex128) * nv
    for m in range(nper):
        for amp, dphi, o in ((1.0, dphiA, 1000), (0.6, dphiB, 5000)):
            pos = m * P + o
            if pos + lb <= n:
                x1[pos:pos + lb] += amp * blk
                x2[pos:pos + lb] += amp * blk * np.exp(1j * dphi)
    inst = _cell_instances(x1, x2, pci, 0.0, sp, freq, 0.0)
    tgt = [i for i in inst if i["pci"] in (pci, None)]
    got = sorted(i["bearing"] for i in tgt)
    times = sorted(i["timing_ms"] for i in tgt)
    ok = (len(tgt) >= 2 and any(abs(b - angA) < 6 for b in got) and any(abs(b - angB) < 6 for b in got)
          and (times[-1] - times[0]) > 0.5)         # the twins must be separable by frame timing too
    for i in sorted(tgt, key=lambda d: -d["strength"]):
        print("  PCI %s  bearing %+.1f deg  t=%.2f ms  coh %.2f  strength %.0fx" % (i["pci"], i["bearing"],
                                                                                    i["timing_ms"], i["coh"],
                                                                                    i["strength"]))
    print("  (true bearings: %+.0f and %+.0f, same PCI %d = clone)" % (angA, angB, pci))
    # per-burst rows: every 5 ms sync burst of each tower on its own, with its own bearing, 5 ms apart
    import io
    import types
    fh = io.StringIO()
    a = types.SimpleNamespace(earfcn=6300)
    _write_cell_bursts(fh, a, pci, freq / 1e6, sorted(tgt, key=lambda d: -d["strength"]), 1000.0, sp, lam, 0.0)
    rows = [r.split(",") for r in fh.getvalue().strip().split("\n")]
    by = {}
    for r in rows:
        by.setdefault(r[5].split(" ")[0], []).append((float(r[0][17:]), float(r[10])))
    ok_b = len(by) >= 2
    for name, lst in sorted(by.items()):
        ts = [t for t, _ in lst]
        gaps = [round((b2 - b1) * 1e3, 2) for b1, b2 in zip(ts, ts[1:])]
        brs = [b for _, b in lst]
        want = angA if name == "sync" else angB
        med_b = sorted(brs)[len(brs) // 2]
        # one 71 us sync burst carries little energy, so single-burst bearings scatter (more on a weak cell);
        # their median must sit on the truth and none may be wild
        good = all(abs(g - 5.0) < 0.01 for g in gaps) and abs(med_b - want) < 4 and all(abs(b - want) < 20
                                                                                        for b in brs)
        ok_b = ok_b and good
        print("  per burst %-7s %d bursts, every %.2f ms, bearings %+.1f..%+.1f, median %+.1f (true %+.0f)  %s"
              % (name, len(lst), gaps[0] if gaps else 0, min(brs), max(brs), med_b, want, "ok" if good else "FAIL"))
    ok = ok and ok_b
    print("cell-gated self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def crs_bearing_selftest():
    """CRS-pilot bearing. One cell's reference pilots arrive at two antennas with a known phase offset; the
    bearing must come back near the true angle, using many pilots across the band - the "decoding helps DF"
    path. Tested at 1.92 MHz (6 RB, central comb) and 15.36 MHz (50 RB, a MIB-wide 10 MHz cell) to show the
    pilot count climbing with bandwidth."""
    import lte_cancel as K
    rng = np.random.default_rng(3)
    pci = 21
    freq = 806e6
    sp = 0.18
    lam = C_LIGHT / freq
    ok_all = True
    for rate, n_rb, ang in ((1.92e6, 6, 20.0), (15.36e6, 50, -35.0)):
        dphi = 2 * math.pi * sp * math.sin(math.radians(ang)) / lam
        x1 = K._synth(rate, pci, n_rb, 2, 0.06, 500, 1.0, cfo_hz=0.0, data_load=0.3, seed=7)
        nv = 0.03 * float(np.mean(np.abs(x1)))
        x1 = x1 + (rng.standard_normal(len(x1)) + 1j * rng.standard_normal(len(x1))).astype(np.complex64) * nv
        x2 = (x1 * np.exp(1j * dphi)).astype(np.complex64) \
            + (rng.standard_normal(len(x1)) + 1j * rng.standard_normal(len(x1))).astype(np.complex64) * nv
        r = _crs_bearing(x1, x2, pci, 0.0, rate, sp, freq, 0.0, n_rb=n_rb)
        good = r is not None and abs(r["bearing"] - ang) < 6
        ok_all = ok_all and good
        if r:
            print("  %5.2f MHz  %2d RB  bearing %+.1f deg (true %+.0f)  coh %.2f  %d pilots  %s"
                  % (rate / 1e6, n_rb, r["bearing"], ang, r["coh"], r["n_re"], "ok" if good else "FAILED"))
        else:
            print("  %5.2f MHz  %2d RB  no bearing  FAILED" % (rate / 1e6, n_rb))
    print("CRS-bearing self-test %s" % ("passed" if ok_all else "FAILED"))
    return 0 if ok_all else 1


def _dsss_frame_samples(psdu, mbps, rate):
    """How many samples (at rate) an 802.11b long-preamble frame spans: 192 us preamble+header, then the PSDU at
    1 or 2 Mbps."""
    return int((192.0 + 8.0 * len(psdu) / float(mbps or 1)) * rate / 1e6)


def _to_20msps(x1, x2):
    """Both antennas 22 -> 20 Msps in one call, as four float32 columns (the same numbers as resample_poly on each
    complex antenna, ~40% faster)."""
    from scipy.signal import resample_poly
    r = resample_poly(np.stack([x1.real, x1.imag, x2.real, x2.imag], 1), 10, 11, axis=0)
    return [(r[:, 0] + 1j * r[:, 1]).astype(np.complex64), (r[:, 2] + 1j * r[:, 3]).astype(np.complex64)]


def wifi_target_bursts(xs, rate, band, target):
    """Every frame the target MAC transmitted in a two-antenna recording -> (bursts, others).
    bursts: list of {s, e, kind, mbps, snr, sub} in sample indices of xs (at rate), overlapping detections merged.
    others: how many other Wi-Fi packets were on the channel (ignored).
    2.4 GHz (recorded at 22 Msps): 802.11b frames (1/2 Mbps - what most 2.4 GHz beacons use) decoded on each antenna,
    plus 802.11g (OFDM) frames after resampling to 20 Msps. 5 GHz: OFDM only. Only frames whose checksum is right
    and whose transmitter address is the target count, so a collision or another device never feeds the bearing."""
    import wifi_phy as W
    target = target.lower()
    x1, x2 = xs[0], xs[1]
    n = min(len(x1), len(x2))
    found, others = [], 0
    if band == "2.4" and abs(rate - W.DSSS_RATE) < 1:
        for x in (x1, x2):                           # 802.11b decodes far below the noise on one antenna already
            for fr in W.dsss_decode(x[:n], rate):
                psdu = fr.get("psdu")
                if not psdu or not W.crc_ok(psdu):
                    continue
                hdr = W.mac_header(psdu)
                if hdr is None or hdr["tx"] != target:
                    others += 1
                    continue
                s = max(0, int(fr["start"]))
                e = min(n, int(fr["start"]) + _dsss_frame_samples(psdu, fr.get("rate", 1), rate))
                found.append({"s": s, "e": e, "kind": "11b", "mbps": fr.get("rate"), "snr": fr.get("snr_db"),
                              "sub": hdr["subtype"]})
        ys = _to_20msps(x1[:n], x2[:n])
    else:
        ys = [x1[:n], x2[:n]]
    scale = rate / W.OFDM_RATE
    st = {}
    # decode only the first 16 bytes of every OFDM packet (up to the transmitter address); the whole frame (and its
    # checksum) only for the target's - far less work on a busy channel than decoding everything.
    want = (lambda head: len(head) >= 16 and W.mac(head[10:16]) == target)
    n_ofdm = 0
    for fr in W.ofdm_decode(ys, W.OFDM_RATE, want=want, stats=st, want_bytes=16):
        psdu = fr.get("psdu")
        if not psdu or not W.crc_ok(psdu):
            continue
        hdr = W.mac_header(psdu)
        if hdr is None or hdr["tx"] != target:
            continue
        n_ofdm += 1
        s = int(round(fr["start"] * scale))
        e = min(n, int(round((fr["start"] + _ofdm_frame_samples(psdu, fr.get("rate", 6))) * scale)))
        found.append({"s": s, "e": e, "kind": "OFDM", "mbps": fr.get("rate"), "snr": fr.get("snr_db"),
                      "sub": hdr["subtype"]})
    others += max(0, st.get("packets", 0) - n_ofdm)
    found.sort(key=lambda b: b["s"])
    bursts = []
    for b in found:                                  # the same 11b frame decoded on both antennas -> one burst
        if bursts and b["s"] < bursts[-1]["e"]:
            bursts[-1]["e"] = max(bursts[-1]["e"], b["e"])
            continue
        if b["e"] - b["s"] >= 160:
            bursts.append(b)
    return bursts, others


def _burst_cross(x1, x2, bursts):
    """Sum over the target's bursts of conj(x1).x2 (phase of RX2 against RX1) and each antenna's power."""
    cross = p1 = p2 = 0j
    for b in bursts:
        a1, a2 = x1[b["s"]:b["e"]], x2[b["s"]:b["e"]]
        cross += np.vdot(a1, a2)
        p1 += np.vdot(a1, a1)
        p2 += np.vdot(a2, a2)
    return cross, p1.real, p2.real


def _wifi_bearing(cross, p1, p2, spacing, lam, cal_phase):
    """(bearing deg, coherence, dphi rad) from summed cross/power, or None."""
    if not (p1 > 0 and p2 > 0 and abs(cross) > 0):
        return None
    dphi = math.atan2(cross.imag, cross.real) - cal_phase
    dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
    coh = abs(cross) / (p1 ** 0.5 * p2 ** 0.5)
    s = max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))
    return math.degrees(math.asin(s)), coh, dphi


def wifi_iq_slice(x1, x2, bursts, pad=200, max_samples=4000000):
    """The target's bursts (plus a little either side) cut out of a two-antenna recording, as 16-bit interleaved
    I1 Q1 I2 Q2 (the same layout the cell DF saves), with one SigMF capture segment per burst. -> (raw, segs)."""
    n = min(len(x1), len(x2))
    parts, segs, at = [], [], 0
    for b in bursts:
        s, e = max(0, b["s"] - pad), min(n, b["e"] + pad)
        if e <= s or at + (e - s) > max_samples:
            continue
        a = np.empty((e - s, 4), np.float32)
        a[:, 0], a[:, 1] = x1[s:e].real, x1[s:e].imag
        a[:, 2], a[:, 3] = x2[s:e].real, x2[s:e].imag
        parts.append(np.clip(np.round(a * 2048.0), -2048, 2047).astype(np.int16))
        segs.append({"file_start": at, "capture_offset": s, "n": e - s, "kind": b["kind"], "mbps": b["mbps"],
                     "subtype": b["sub"], "snr_db": None if b["snr"] is None else round(float(b["snr"]), 1)})
        at += e - s
    if not parts:
        return None, []
    return np.concatenate(parts), segs


def gated_selftest():
    """Two devices on one channel at different angles. The gate must lock to the target and ignore the decoy -
    on 5 GHz (OFDM only) and on 2.4 GHz with the target's beacon in 802.11b (1 Mbps) and a decoy in 802.11g."""
    import wifi_phy as W
    from scipy.signal import resample_poly
    rng = np.random.default_rng(5)
    target = "66:77:88:99:aa:bb"
    decoy = "12:34:56:78:9a:bc"
    ap = "aa:bb:cc:00:11:22"
    tgt_ang, dec_ang = 28.0, -50.0
    ok_all = True

    def data_frame(src):
        hdr = bytes([0x88, 0x41, 0, 0]) + bytes.fromhex(ap.replace(":", "")) + bytes.fromhex(src.replace(":", "")) \
              + bytes.fromhex(ap.replace(":", "")) + bytes([0, 0])
        return W.with_fcs(hdr + b"\x00" * 60)

    def beacon(src):
        return W.beacon_frame(src, "TargetNet", 6)

    for band, freq, rate, sp in (("5", 5180e6, WIFI_RATE, 0.025), ("2.4", 2437e6, W.DSSS_RATE, 0.06)):
        lam = C_LIGHT / freq
        dphi_t = 2 * math.pi * sp * math.sin(math.radians(tgt_ang)) / lam
        dphi_d = 2 * math.pi * sp * math.sin(math.radians(dec_ang)) / lam
        n = int(0.06 * rate)
        nv = 1e-4
        x1 = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (nv / 2) ** 0.5).astype(np.complex64)
        x2 = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (nv / 2) ** 0.5).astype(np.complex64)
        pos = int(0.002 * rate)
        plan = [(target, dphi_t), (decoy, dphi_d), (target, dphi_t), (decoy, dphi_d)]
        for i, (src, dphi) in enumerate(plan):
            if band == "2.4" and src == target:
                y = W.dsss_tx(beacon(src), 1, rate).astype(np.complex64)          # 802.11b 1 Mbps beacon
            else:
                y = W.ofdm_tx(data_frame(src), 6).astype(np.complex64)
                if abs(rate - WIFI_RATE) > 1:
                    y = resample_poly(y, 11, 10).astype(np.complex64)
            y = y * (nv * 10 ** (20 / 10) / np.mean(np.abs(y) ** 2)) ** 0.5
            if pos + len(y) > n:
                break
            x1[pos:pos + len(y)] += y
            x2[pos:pos + len(y)] += y * np.exp(1j * dphi)
            pos += len(y) + int(0.001 * rate)
        bursts, others = wifi_target_bursts([x1, x2], rate, band, target)
        cross, p1, p2 = _burst_cross(x1, x2, bursts)
        r = _wifi_bearing(cross, p1, p2, sp, lam, 0.0)
        kinds = sorted({b["kind"] for b in bursts})
        good = r is not None and len(bursts) >= 2 and abs(r[0] - tgt_ang) < 5.0
        raw, segs = wifi_iq_slice(x1, x2, bursts)
        good = good and raw is not None and raw.shape[1] == 4 and len(segs) == len(bursts)
        ok_all = ok_all and good
        if r:
            print("  %s GHz: %d bursts from target (%s), %d other packet(s) ignored -> bearing %+.1f deg (true %+.0f, "
                  "decoy at %+.0f)  coh %.2f  IQ slice %d samples  %s"
                  % (band, len(bursts), "+".join(kinds), others, r[0], tgt_ang, dec_ang, r[1],
                     0 if raw is None else len(raw), "ok" if good else "FAIL"))
        else:
            print("  %s GHz: no target bursts decoded - FAIL" % band)
    print("gated self-test %s" % ("passed" if ok_all else "FAILED"))
    return 0 if ok_all else 1


def _annotate(x1, x2, bursts):
    """Add each burst's own cross-product and powers (c, p1, p2) - all the bearing maths needs from the samples."""
    for b in bursts:
        b["c"], b["p1"], b["p2"] = _burst_cross(x1, x2, [b])
    return bursts


class _EnergyGate(object):
    """"Skip empty air", step 1: before a block goes to the (expensive) decoders, look at its power in 16 us steps
    on both antennas. If no step rises 3 dB over the channel's noise floor, nothing was transmitted in it - no
    frame can be decoded from it - so it is counted as looked at and never decoded. The floor is learnt from the
    quiet parts of the blocks (their 10th-percentile power), so it follows gain changes. Step 2 is in the worker
    (_active_regions): of a block that does have something on air, only the busy parts are decoded."""

    def __init__(self, rate, win_s=16e-6, over_db=3.0):
        self.w = max(8, int(rate * win_s) // 2)          # samples per step after taking every 2nd sample
        self.k = 10 ** (over_db / 10.0)
        self.floor = None
        self.empty = self.total = 0

    def active(self, raw):
        x = raw[::2].astype(np.float32)
        p = (x * x).sum(axis=1)
        m = len(p) // self.w
        if m < 4:
            return True
        win = p[:m * self.w].reshape(m, self.w).mean(axis=1)
        low = float(np.percentile(win, 10))
        if self.floor is None:
            self.floor = low
        elif low < self.floor * 2.0:                     # a quiet part of the air: follow the floor (gain moves)
            self.floor = 0.8 * self.floor + 0.2 * low
        self.total += 1
        if float(win.max()) > self.k * max(self.floor, 1.0):
            return True
        self.empty += 1
        return False


def _active_regions(x1, x2, rate, win_s=16e-6, over_db=3.0, pad_s=150e-6, max_frac=0.6):
    """The parts of a block with something on air: 16 us steps whose power (both antennas) is 3 dB over the
    block's quiet level, widened by 150 us each side (the decoders need a little air before a preamble) and
    merged. When most of the block is busy, the whole block. -> [(start, end), ...] sample indices."""
    n = len(x1)
    w = max(16, int(rate * win_s))
    m = n // w
    if m < 8:
        return [(0, n)]
    p = (np.abs(x1[:m * w]) ** 2 + np.abs(x2[:m * w]) ** 2).reshape(m, w).mean(axis=1)
    quiet = float(np.percentile(p, 10))
    on = p > (10 ** (over_db / 10.0)) * max(quiet, 1e-12)
    if not on.any():
        return []
    padw = int(math.ceil(pad_s * rate / w))
    idx = np.nonzero(on)[0]
    regions = []
    for i in idx:
        a, b = max(0, (i - padw) * w), min(n, (i + 1 + padw) * w)
        if regions and a <= regions[-1][1]:
            regions[-1][1] = max(regions[-1][1], b)
        else:
            regions.append([a, b])
    if sum(b - a for a, b in regions) > max_frac * n:
        return [(0, n)]
    return [(a, b) for a, b in regions]


def _stream_block(raw, rate, band, target, want_iq, gate=True):
    """One block of the continuous stream, in a worker process: decode, gate on the target MAC, and return only
    what the main process needs - the target's bursts with their cross-products, the count of other packets, and
    (if asked) the bursts' IQ slice. -> (bursts, others, (iq_raw, segs) or None, decode ms)."""
    import iq_stream as Q
    t = time.perf_counter()
    x1, x2 = Q.to_iq(raw)
    regions = _active_regions(x1, x2, rate) if gate else [(0, len(x1))]
    bursts, others = [], 0
    for ra, rb in regions:                           # decode only where something was on air
        bs, o = wifi_target_bursts([x1[ra:rb], x2[ra:rb]], rate, band, target)
        for b in bs:
            b["s"] += ra
            b["e"] += ra
        bursts += bs
        others += o
    _annotate(x1, x2, bursts)
    iq = wifi_iq_slice(x1, x2, bursts) if (want_iq and bursts) else None
    return bursts, others, iq, (time.perf_counter() - t) * 1e3


class WifiDF(object):
    """What happens with the target's bursts, the same in both modes (one recording at a time, or the continuous
    stream): a bearing for EVERY burst (exact on-air time, length, type, bearing, coherence, and the delay from the
    burst being on air to its bearing coming out) to df_bursts.csv; the steadier bearing over the last --average
    blocks to df.csv; and, on lock, the bursts' raw IQ."""

    BURST_HDR = ("utc,mac,band,channel,kind,frame,mbps,start_us,dur_us,snr_db,bearing_deg,coherence,dphi_rad,"
                 "delay_ms,mode\n")

    def __init__(self, args, band, freq, rate, lam, mode):
        from collections import deque
        self.args, self.band, self.freq, self.rate, self.lam, self.mode = args, band, freq, rate, lam, mode
        self.target = args.mac.lower()
        self.label = "AP %s (gated)" % self.target
        self.win = deque(maxlen=max(1, args.average))
        self.nburst = self.n11b = 0
        self.delays = deque(maxlen=200)
        self.printed = [0.0, 0, 0]                   # [second, lines this second, suppressed]
        self.csv = self.bcsv = None
        if args.csv:
            path = os.path.expanduser(args.csv)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            new = not os.path.exists(path)
            self.csv = open(path, "a")
            if new:
                self.csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
            bpath = os.path.join(os.path.dirname(path) or ".", "df_bursts.csv")
            newb = not os.path.exists(bpath)
            self.bcsv = open(bpath, "a")
            if newb:
                self.bcsv.write(self.BURST_HDR)
        self.iq_writer, self.iq_last = None, [0.0]
        if getattr(args, "save_iq", "none") != "none":
            try:
                from lte_track import IQWriter
                self.iq_writer = IQWriter(args.iq_dir, args.iq_max_gb, prefix="dfwifi_")
                C.info("  saving the target's bursts as IQ to %s (%s)" % (args.iq_dir,
                       "every block" if args.save_iq == "all" else "on lock, <=1 per %.0fs" % args.iq_every))
            except Exception as e:                   # noqa: BLE001
                C.warn("  could not start IQ saving: %s" % e)

    def _burst_line(self, text):
        """Per-burst lines are printed, but at most 10 a second (a busy client sends hundreds); all go to the CSV."""
        now = int(time.time())
        if now != self.printed[0]:
            if self.printed[2]:
                C.info("    (+%d more bursts that second - all in df_bursts.csv)" % self.printed[2])
            self.printed[:] = [now, 0, 0]
        if self.printed[1] < 10:
            self.printed[1] += 1
            C.clear_status()
            C.info(text)
        else:
            self.printed[2] += 1

    def handle(self, bursts, t_first, iq=None):
        """bursts of one block (with c/p1/p2 from _annotate; s/e are sample indices into the block) whose first
        sample was on air at host time t_first. iq: () -> (raw, segs) of the bursts, for saving on lock.
        -> the windowed (bearing, coherence, dphi) or None."""
        args = self.args
        now = time.time()
        for b in bursts:
            r = _wifi_bearing(b["c"], b["p1"], b["p2"], args.spacing, self.lam, args.cal_phase)
            t_b = t_first + b["s"] / self.rate
            dur_us = (b["e"] - b["s"]) / self.rate * 1e6
            delay_ms = (now - (t_first + b["e"] / self.rate)) * 1e3        # burst finished on air -> bearing out
            self.delays.append(delay_ms)
            self.nburst += 1
            self.n11b += b["kind"] == "11b"
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t_b)) + ".%06d" % int((t_b % 1) * 1e6)
            if self.bcsv:
                self.bcsv.write("%s,%s,%s,%d,%s,%s,%s,%.0f,%.0f,%s,%s,%s,%s,%.0f,%s\n" % (
                    stamp, self.target, self.band, args.channel, b["kind"], b["sub"], b["mbps"],
                    (t_b % 1) * 1e6, dur_us, "" if b["snr"] is None else "%.1f" % b["snr"],
                    "" if r is None else "%.2f" % r[0], "" if r is None else "%.3f" % r[1],
                    "" if r is None else "%.4f" % r[2], delay_ms, self.mode))
            self._burst_line("    burst %s  %-4s %-10s %4.0f us  %s  delay %4.0f ms" % (
                stamp[11:], b["kind"], b["sub"], dur_us,
                ("bearing %+5.1f deg coh %.2f" % (r[0], r[1])) if r else "no bearing", delay_ms))
        if self.bcsv and bursts:
            self.bcsv.flush()
        if bursts:
            self.win.append((sum(b["c"] for b in bursts), sum(b["p1"] for b in bursts),
                             sum(b["p2"] for b in bursts)))
        if not self.win:
            return None
        r = _wifi_bearing(sum(w[0] for w in self.win), sum(w[1] for w in self.win), sum(w[2] for w in self.win),
                          args.spacing, self.lam, args.cal_phase)
        if r is None or not bursts:
            return r
        br, coh, dphi = r
        if self.csv:
            self.csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), self.label, self.freq, br, coh, dphi))
            self.csv.flush()
        if self.iq_writer is not None and (args.save_iq == "all" or
                                           (coh >= 0.5 and now - self.iq_last[0] >= args.iq_every)):
            self._save_iq(iq, t_first, r)
        return r

    def _save_iq(self, iq, t_first, r):
        args = self.args
        br, coh, dphi = r
        raw, segs = (iq() if callable(iq) else iq) if iq is not None else (None, [])
        if raw is None:
            return
        now = time.time()
        self.iq_last[0] = now
        name = "dfwifi_ch%d_%s_%s" % (args.channel, self.target.replace(":", ""),
                                      time.strftime("%Y%m%d_%H%M%S", time.gmtime(now)))

        def iso(t):
            return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".%06dZ" % int((t % 1) * 1e6)
        meta = {"global": {
            "core:datatype": "ci16_le", "core:sample_rate": self.rate, "core:version": "1.0.0",
            "core:num_channels": 2, "core:hw": "BladeRF 2.0 micro",
            "core:description": "Wi-Fi direction-find target %s, %s GHz channel %d (%d MHz): only its own frames, "
                                "cut from the %s. RX1+RX2 interleaved per sample (I1 Q1 I2 Q2), full scale 2048, "
                                "DC removed." % (self.target, self.band, args.channel, self.freq,
                                                 "continuous stream" if self.mode == "stream" else "capture"),
            "wifi:mac": self.target, "wifi:band": self.band, "wifi:channel": args.channel,
            "df:bearing_deg": round(br, 2), "df:coherence": round(coh, 3), "df:dphi_rad": round(dphi, 4),
            "df:spacing_m": args.spacing, "df:cal_phase_rad": args.cal_phase, "df:mode": self.mode},
            "captures": [{"core:sample_start": sg["file_start"], "core:frequency": self.freq * 1e6,
                          "core:datetime": iso(t_first + sg["capture_offset"] / self.rate)} for sg in segs],
            "annotations": [{"core:sample_start": sg["file_start"], "core:sample_count": sg["n"],
                             "core:label": "%s %s %s Mbps" % (sg["kind"], sg["subtype"], sg["mbps"]),
                             "wifi:capture_offset": sg["capture_offset"], "wifi:snr_db": sg["snr_db"]}
                            for sg in segs]}
        try:
            self.iq_writer.save(name, raw, meta)
        except Exception as e:                       # noqa: BLE001
            C.warn("  could not save IQ: %s" % e)

    def status(self, r, nb, others):
        if r is not None and nb:
            br, coh, _ = r
            col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
            C.status("  %s  %s  bearing %s %s  confidence %.2f  (%d burst(s) now, %d total, %d of them 802.11b)"
                     % (C.now_stamp(), self.target, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, nb,
                        self.nburst, self.n11b))
        elif r is not None:
            C.status("  %s  %s  nothing from this MAC in this block (%d other packet(s)) - holding %+.1f deg"
                     % (C.now_stamp(), self.target, others, r[0]))
        else:
            C.status("  %s  %s  no frames from this MAC yet (%d other packet(s) on the channel) - is it on this "
                     "channel and active?" % (C.now_stamp(), self.target, others))

    def close(self):
        for f in (self.csv, self.bcsv):
            if f:
                f.close()
        if self.iq_writer is not None:
            self.iq_writer.close()


def _apply_cal(args, key):
    """Use the zero offset saved for this frequency (the dashboard's "zero here" button writes --cal-file:
    {"lte:6400": {"cal_phase": rad, ...}, "wifi:2.4:6": {...}}). A --cal-phase given by hand is the fallback."""
    if not hasattr(args, "_cal_cli"):
        args._cal_cli = getattr(args, "cal_phase", 0.0)
    args.cal_phase = args._cal_cli
    path = getattr(args, "cal_file", None)
    if not path:
        return
    try:
        with open(path) as f:
            e = (json.load(f) or {}).get(key)
    except (OSError, ValueError):
        return
    if e and e.get("cal_phase") is not None:
        args.cal_phase = float(e["cal_phase"])
        C.info("zero offset for %s: %+.3f rad (set %s)" % (key, args.cal_phase, e.get("utc", "?")))


def _wifi_setup(args):
    import wifi_decode as WD
    import wifi_phy as W
    band = args.band
    freq = WD.ch_freq(band, args.channel)
    lam = C_LIGHT / (freq * 1e6)
    _apply_cal(args, "wifi:%s:%s" % (band, args.channel))
    # 2.4 GHz is recorded at 22 Msps for the 802.11b search; an AP with 802.11b off (no "b" in its standards) sends
    # only OFDM, so --ofdm-only records at 20 Msps and skips the 802.11b search and the 22->20 Msps conversion.
    rate = W.DSSS_RATE if (band == "2.4" and not getattr(args, "ofdm_only", False)) else WIFI_RATE
    if band == "2.4" and getattr(args, "ofdm_only", False):
        C.info("  OFDM only: 802.11b off for this target - recording 20 Msps, no 802.11b search (faster)")
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq))
    return band, freq, lam, rate


def stream_selftest(seconds=6.0):
    """Continuous mode without a radio: 2 s of simulated 2.4 GHz air (target beacons in 802.11b every 102.4 ms, a
    decoy's OFDM frames in between) played in real time through the rolling buffer. Every beacon analysed must
    come out once (no duplicates from the block overlap), with the right bearing and ~102.4 ms apart."""
    import tempfile
    import types
    import iq_stream as Q
    import wifi_phy as W
    from scipy.signal import resample_poly
    rng = np.random.default_rng(11)
    rate, band, ch = W.DSSS_RATE, "2.4", 6
    freq = 2437e6
    sp, tgt_ang, dec_ang = 0.06, -22.0, 40.0
    lam = C_LIGHT / freq
    target, decoy, ap = "66:77:88:99:aa:bb", "12:34:56:78:9a:bc", "aa:bb:cc:00:11:22"
    dphi_t = 2 * math.pi * sp * math.sin(math.radians(tgt_ang)) / lam
    dphi_d = 2 * math.pi * sp * math.sin(math.radians(dec_ang)) / lam
    period = int(0.1024 * rate)
    n = 20 * period                                  # the loop is a whole number of beacon periods
    nv = 1e-4
    x1 = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (nv / 2) ** 0.5).astype(np.complex64)
    x2 = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * (nv / 2) ** 0.5).astype(np.complex64)
    bcn = W.dsss_tx(W.beacon_frame(target, "TargetNet", ch), 1, rate).astype(np.complex64)
    bcn *= (nv * 10 / np.mean(np.abs(bcn) ** 2)) ** 0.5                         # +10 dB
    hdr = bytes([0x88, 0x41, 0, 0]) + bytes.fromhex(ap.replace(":", "")) + bytes.fromhex(decoy.replace(":", "")) \
        + bytes.fromhex(ap.replace(":", "")) + bytes([0, 0])
    dec = resample_poly(W.ofdm_tx(W.with_fcs(hdr + b"\x00" * 200), 6), 11, 10).astype(np.complex64)
    dec *= (nv * 100 / np.mean(np.abs(dec) ** 2)) ** 0.5                        # decoy 10 dB stronger
    n_bcn = 0
    for p in range(int(0.003 * rate), n - len(bcn), period):
        x1[p:p + len(bcn)] += bcn
        x2[p:p + len(bcn)] += bcn * np.exp(1j * dphi_t)
        n_bcn += 1
        q = p + len(bcn) + int(0.01 * rate)
        if q + len(dec) < n:
            x1[q:q + len(dec)] += dec
            x2[q:q + len(dec)] += dec * np.exp(1j * dphi_d)
    raw = Q.from_iq(x1, x2)
    tmp = tempfile.mkdtemp()
    args = types.SimpleNamespace(mac=target, band=band, channel=ch, spacing=sp, cal_phase=0.0, average=5,
                                 workers=3, secs=0.1, gain=40, buffer=2.0, csv=os.path.join(tmp, "df.csv"), save_iq="none",
                                 iq_dir=tmp, iq_every=5.0, iq_max_gb=1.0, timing=False)
    st = Q.ArrayStream(raw, rate, buffer_s=2.0).start()
    run_wifi_stream(args, stream=st, max_s=seconds)
    rows = []
    with open(os.path.join(tmp, "df_bursts.csv")) as fh:
        next(fh)
        for line in fh:
            f = line.strip().split(",")
            rows.append((f[0], float(f[10]), float(f[11]), float(f[13])))
    ok = len(rows) >= 5
    bad_b = [r for r in rows if abs(r[1] - tgt_ang) > 4]
    import calendar
    ts = [calendar.timegm(time.strptime(r[0][:19], "%Y-%m-%dT%H:%M:%S")) + float("0" + r[0][19:]) for r in rows]
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    dup = [g for g in gaps if g < 0.05]
    per = period / rate
    off = [g for g in gaps if abs(g / per - round(g / per)) > 0.01]
    ok = ok and not bad_b and not dup and not off
    print("  stream: %d beacon bursts out in %.0f s (%d in the 2 s loop), bearings %+.1f..%+.1f (true %+.0f, decoy "
          "%+.0f ignored), duplicates %d, spacing off 102.4 ms %d, delay med %.0f ms  %s"
          % (len(rows), seconds, n_bcn, min(r[1] for r in rows) if rows else 0, max(r[1] for r in rows) if rows else 0,
             tgt_ang, dec_ang, len(dup), len(off), sorted(r[3] for r in rows)[len(rows) // 2] if rows else 0,
             "ok" if ok else "FAIL"))
    print("stream self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


def run_wifi_gated(args):
    """Bearing to ONE Wi-Fi device: decode the channel on both antennas and measure the phase ONLY on the bursts
    the target MAC sent, so other devices on the same channel are ignored. 802.11a/g/n/ac (OFDM, the legacy 20 MHz
    preamble every frame starts with) on 2.4 and 5 GHz, plus 802.11b (1/2 Mbps, most 2.4 GHz beacons) on 2.4 GHz.
    Each burst gets its own bearing and timestamp (df_bursts.csv); the steadier bearing is over the last --average
    blocks that heard the target. --stream: listen continuously through a rolling buffer instead of capture-then-
    process (falls back to this capture mode if the stream cannot start)."""
    if getattr(args, "stream", False):
        rc = run_wifi_stream(args)
        if rc is not None:
            return rc
        C.warn("falling back to capture mode (record %.2f s, decode, repeat)" % args.secs)
    import wifi_decode as WD
    band, freq, lam, rate = _wifi_setup(args)
    target = args.mac.lower()
    C.info("MAC-gated DF: bearing to %s on %s GHz channel %d (%d MHz), ignoring other devices. Ctrl-C to stop."
           % (target, band, args.channel, freq))
    C.info("  capture mode: record %.2f s, decode, repeat (deaf while decoding);  frames gated: %s"
           % (args.secs, "802.11b (1/2 Mbps beacons) + OFDM" if band == "2.4" else "OFDM"))
    args._gain = {band: [args.gain, args.gain]}
    args.dual = True
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    h = WifiDF(args, band, freq, rate, lam, "capture")
    timing = getattr(args, "timing", False)
    try:
        while True:
            t_cap = time.perf_counter()
            xs, t0 = WD.capture(args, band, freq, rate)
            t_cap = time.perf_counter() - t_cap
            if xs is None or len(xs) < 2:
                time.sleep(0.2)
                continue
            x1, x2 = xs[0], xs[1]
            t_proc = time.perf_counter()
            bursts, others = wifi_target_bursts([x1, x2], rate, band, target)
            _annotate(x1, x2, bursts)
            r = h.handle(bursts, t0 or time.time(), iq=lambda: wifi_iq_slice(x1, x2, bursts))
            t_proc = time.perf_counter() - t_proc
            if timing:
                C.info("  timing: capture %.0f ms + acquire 0 ms + bearing %.0f ms = %.0f ms/reading "
                       "(chunk %.0f ms at %.2f Msps)  %d target burst(s), %d other packet(s)"
                       % (t_cap * 1e3, t_proc * 1e3, (t_cap + t_proc) * 1e3, len(x1) / rate * 1e3, rate / 1e6,
                          len(bursts), others))
            h.status(r, len(bursts), others)
    except KeyboardInterrupt:
        C.clear_status()
        print("\nheard %d bursts from %s (%d of them 802.11b)" % (h.nburst, target, h.n11b) if h.nburst else
              "\nno frames from %s were heard - it may be idle or on another channel" % target)
    finally:
        C.ignore_ctrl_c()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:
                pass
            L.RADIO[0] = None
        h.close()
    return 0


def run_wifi_stream(args, stream=None, max_s=None):
    """Continuous MAC-gated Wi-Fi DF: the radio streams into a rolling buffer (--buffer s, default 2) and blocks of
    --secs (plus a 25 ms overlap, longer than any 802.11b frame, so a burst cut by a block edge is taken whole from
    the next block) are decoded by --workers processes in parallel, results taken in order. A block that falls out
    of the buffer before it is picked up is skipped and counted ("don't keep anything older than the buffer unless
    decoded"). Every second a 'stream:' line says how far behind the radio we are, how much of the air time was
    analysed, gaps, decode time per block and the burst on-air -> bearing delay. Returns None if the stream cannot
    start (the caller falls back to capture mode). stream/max_s: a ready stream and a time limit, for the self-test."""
    import iq_stream as Q
    from collections import deque
    band, freq, lam, rate = _wifi_setup(args)
    target = args.mac.lower()
    own = stream is None
    if own:
        try:
            stream = Q.open_stream(freq * 1e6, rate, args.gain, args.gain, buffer_s=args.buffer)
        except Exception as e:                       # noqa: BLE001
            C.warn("continuous stream could not start: %s" % e)
            return None
    workers = max(1, int(getattr(args, "workers", 3) or 1))
    pool = None
    if workers > 1:
        import concurrent.futures as CF
        import multiprocessing as MP
        try:
            pool = CF.ProcessPoolExecutor(workers, mp_context=MP.get_context("fork"))
        except Exception as e:                       # noqa: BLE001
            C.warn("could not start %d decode workers (%s) - decoding in one process" % (workers, e))
            workers = 1
    C.info("MAC-gated DF (continuous): bearing to %s on %s GHz channel %d (%d MHz). Ctrl-C to stop."
           % (target, band, args.channel, freq))
    C.info("  streaming %.2f Msps x 2 antennas into a %.1f s buffer; %.0f ms blocks decoded by %d worker(s); "
           "frames gated: %s%s" % (rate / 1e6, stream.buffer_s, args.secs * 1e3, workers,
                                   "802.11b (1/2 Mbps beacons) + OFDM" if band == "2.4" else "OFDM",
                                   "" if stream.gap_check else "  (radio gap check off)"))
    h = WifiDF(args, band, freq, rate, lam, "stream")
    want_iq = h.iq_writer is not None
    ring = stream.ring
    step = max(int(rate * 0.02), int(rate * args.secs))
    overlap = int(rate * 0.025)
    pos = ring.head                                  # start from "now"
    start_head = pos
    analysed = skipped = nblk = 0
    gate = None if getattr(args, "no_energy_gate", False) else _EnergyGate(rate)
    last_end = -1                                    # absolute end of the last burst taken (de-duplicates overlap)
    gain = [args.gain, args.gain]
    inflight = deque()                               # (a, future-or-result) in block order
    last_stat, dec_ms = time.time(), deque(maxlen=50)
    t_begin = time.time()
    try:
        while True:
            if max_s is not None and time.time() - t_begin > max_s:
                break
            if stream.error:
                C.warn("stream stopped: %s" % stream.error)
                break
            busy = False
            # hand out blocks while a worker is free and the radio has written a whole block past `pos`
            while len(inflight) < workers and ring.head - pos >= step + overlap:
                if pos < ring.oldest() + overlap:    # fell out of the buffer before we got to it
                    new = ring.head - step - overlap
                    skipped += new - pos
                    pos = new
                a = pos
                raw = ring.read(a, a + step + overlap)
                if raw is None:
                    pos = ring.head - step - overlap
                    continue
                nblk += 1
                if nblk % 5 == 0:                    # gain: back off on clipping, step up when very quiet
                    for i in range(2):
                        iq = raw[::4, 2 * i:2 * i + 2]
                        clip = float(np.mean(np.abs(iq) >= 2047))
                        peak = float(np.max(np.abs(iq))) / 2048.0 if iq.size else 0.0
                        if clip > 1e-4 and gain[i] > 0:
                            gain[i] = max(0, gain[i] - 4)
                            stream.set_gain(*gain)
                        elif peak < 0.02 and gain[i] < 60:
                            gain[i] = min(60, gain[i] + 2)
                            stream.set_gain(*gain)
                if gate is not None and not gate.active(raw):
                    analysed += step                 # nothing on air in this block: looked at, nothing to decode
                    pos = a + step
                    busy = True
                    continue
                if pool is not None:
                    inflight.append((a, pool.submit(_stream_block, raw, rate, band, target, want_iq, gate is not None)))
                else:
                    inflight.append((a, _stream_block(raw, rate, band, target, want_iq, gate is not None)))
                pos = a + step
                busy = True
            # take finished blocks in order
            while inflight:
                a, fut = inflight[0]
                if pool is not None:
                    if not fut.done():
                        break
                    res = fut.result()
                else:
                    res = fut
                inflight.popleft()
                busy = True
                bursts, others, iq, ms = res
                dec_ms.append(ms)
                keep = []
                for bu in bursts:                    # only bursts starting before the overlap (else: next block)
                    s_abs = a + bu["s"]
                    if bu["s"] >= step or s_abs < last_end - 50:
                        continue
                    keep.append(bu)
                    last_end = max(last_end, a + bu["e"])
                r = h.handle(keep, stream.time_of(a), iq=iq)
                analysed += step
                h.status(r, len(keep), others)
            now = time.time()
            if now - last_stat >= 1.0:
                last_stat = now
                total = max(1, ring.head - start_head)
                oldest = inflight[0][0] if inflight else pos
                dl = sorted(h.delays) or [float("nan")]
                pm = sorted(dec_ms) or [float("nan")]
                C.clear_status()
                C.info("  stream: %.2f Msps  buffer %.1f s  behind %.0f ms  analysed %.0f%% of air time  "
                       "skipped %.1f s  gaps %d (%.0f ms)  block %.0f ms decoded in %.0f ms x %d workers  "
                       "bursts %d  delay med %.0f ms  gain %d/%d  empty blocks skipped %.0f%%"
                       % (rate / 1e6, stream.buffer_s, (ring.head - oldest) / rate * 1e3,
                          100.0 * analysed / total, skipped / rate, stream.overruns,
                          stream.gap_samples / rate * 1e3, step / rate * 1e3, pm[len(pm) // 2], workers,
                          h.nburst, dl[len(dl) // 2], gain[0], gain[1],
                          100.0 * gate.empty / max(1, gate.total) if gate else 0.0))
            if not busy:
                time.sleep(0.003)
    except KeyboardInterrupt:
        C.clear_status()
        print("\nheard %d bursts from %s (%d of them 802.11b);  analysed %.0f%% of the air time"
              % (h.nburst, target, h.n11b, 100.0 * analysed / max(1, ring.head - start_head)))
    finally:
        if own:
            C.ignore_ctrl_c()
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        stream.close()
        h.close()
    return 0


def watch_targets(args):
    """Follow the modem's handover file: wait for a target, direction-find it, and switch automatically whenever
    the modem's pick changes (modem_scan.py --pick writes the file). This is the modem -> SDR -> DF chain: the
    modem finds and picks a cell, the DF blade points at it, and when the modem picks a different cell the DF
    blade re-targets without being restarted."""
    import df_target
    path = args.watch_target
    cur = None
    try:
        while True:
            try:
                fp, _allf = df_target.read_target(path)
            except (OSError, ValueError):
                fp = None
            if not fp or fp.get("earfcn") is None or fp.get("pci") is None:
                C.status("  waiting for a handover target in %s ... (run modem_scan.py --pick)" % path)
                time.sleep(args.poll)
                continue
            key = (fp["earfcn"], fp["pci"])
            if key != cur:
                cur = key
                C.clear_status()
                C.info("handover: pointing at %s%s" % (df_target.label(fp),
                       ("  CFO %+.0f Hz" % fp["cfo_hz"]) if fp.get("cfo_hz") is not None else ""))
            args.earfcn, args.pci, args._fp = fp["earfcn"], fp["pci"], fp
            args._watch, args._watch_key, args._watch_poll = path, key, args.poll
            rc = run_cell_gated(args)
            if rc == SWITCH:
                continue                                 # the pick changed - loop and re-target
            if rc == STOP:
                return 0                                 # Ctrl-C
            return rc
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        return 0


# ------------------------------------------------------------------------------------------ 3G (UMTS) PSC-gated DF
UMTS_TARGET_MIN = 3.0            # the target code's best frame position must stand this far above the others


def _umts_instances(y1, y2, psc, psch_thr=8.0):
    """Where THIS cell (primary scrambling code `psc`) is in a two-antenna recording (matched-filtered, 7.68 Msps)
    -> list of (sample of a frame start, score). Every slot-timing peak of the P-SCH (both antennas) is tried
    against the target's own pilot (CPICH) at all 15 frame positions; another cell on the channel never matches.
    Two instances = two transmitters with the same PSC (a clone)."""
    import umts_phy as U
    code = U.primary_code(psc)
    nsl = U.SLOT * U.OS
    peaks = []
    for y in (y1, y2):
        for pk in U.psch_search(y, max_cells=8, thr=psch_thr):
            if all(min(abs(pk["t"] - q), nsl - abs(pk["t"] - q)) > 6 for q in peaks):
                peaks.append(pk["t"])
    out = []
    for t in peaks:
        n = min(4, (len(y1) - t) // nsl - 1)
        if n < 2:
            continue
        e = np.zeros(15)
        for k in range(15):
            for j in range(n):
                s = ((k + j) % 15) * U.SLOT
                cc = np.conj(code[s:s + U.SLOT])
                for y in (y1, y2):
                    v = (y[t + j * nsl:t + (j + 1) * nsl:U.OS] * cc).reshape(10, 256).sum(axis=1)
                    e[k] += float(np.sum(np.abs(v) ** 2))
        k = int(np.argmax(e))
        score = e[k] / (np.median(e) + 1e-30)
        if score < UMTS_TARGET_MIN:
            continue
        start = (t + ((15 - k) % 15) * nsl) % (U.FRAME * U.OS)
        if all(min(abs(start - o[0]), U.FRAME * U.OS - abs(start - o[0])) > 8 for o in out):
            out.append((start, float(score)))
    return out


def _umts_bursts(x1, x2, psc, rate, spacing, lam, cal_phase):
    """Every frame of THIS 3G cell in a two-antenna capture -> list of dicts (sample, SNR dB, bearing, cross,
    powers, instance). The bearing of a frame uses its whole pilot (CPICH): 150 symbols of 256 chips, despread
    with the cell's own scrambling code on both antennas - other cells on the channel and the radio's DC are
    spread away (24 dB)."""
    import umts_phy as U
    x1 = x1 - np.mean(x1)
    x2 = x2 - np.mean(x2)
    y1 = U.to_baseband(x1, rate, 0.0)
    y2 = U.to_baseband(x2, rate, 0.0)
    code = U.primary_code(psc)
    nfr = U.FRAME * U.OS
    out = []
    for inst, (start, _score) in enumerate(_umts_instances(y1, y2, psc), 1):
        pos = start
        while pos + nfr + 8 <= len(y1):
            d1, e1 = U.cpich_timing(y1, pos, code, span=2, nsym=40)
            d2, e2 = U.cpich_timing(y2, pos, code, span=2, nsym=40)
            d = (d1 * e1 + d2 * e2) / (e1 + e2 + 1e-30)
            p0 = int(round(pos + d))
            if p0 < 0 or p0 + nfr > len(y1):
                break
            u1 = (y1[p0:p0 + nfr:U.OS] * np.conj(code)).reshape(150, 256).sum(axis=1)
            u2 = (y2[p0:p0 + nfr:U.OS] * np.conj(code)).reshape(150, 256).sum(axis=1)
            cross = complex(np.vdot(u1, u2))            # sum conj(RX1) * RX2 over the frame's pilot symbols
            p1 = float(np.vdot(u1, u1).real)
            p2 = float(np.vdot(u2, u2).real)
            coh = abs(cross) / ((p1 * p2) ** 0.5 + 1e-30)
            # pilot SNR: how steady the pilot is from symbol to symbol (frequency error removed)
            r = u1[1:] * np.conj(u1[:-1])
            snr = abs(np.mean(r)) / (np.mean(np.abs(u1) ** 2) - abs(np.mean(r)) + 1e-30)
            dphi = math.atan2(cross.imag, cross.real) - cal_phase
            dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
            br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * spacing)))))
            out.append({"t": p0, "snr": 10 * math.log10(max(snr, 1e-3)), "bearing": br, "dphi": dphi,
                        "cross": cross, "p1": p1, "p2": p2, "coh": coh, "inst": inst})
            pos = p0 + nfr
    out.sort(key=lambda b: b["t"])
    return out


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


def run_umts_gated(args):
    """PSC-gated 3G DF: a bearing to ONE cell (by primary scrambling code) on its UARFCN, from its own pilot."""
    import umts_phy as U
    freq_mhz = U.uarfcn_mhz(args.uarfcn)
    if freq_mhz is None:
        C.warn("UARFCN %d is not a 3G downlink channel" % args.uarfcn)
        return 2
    freq_hz = freq_mhz * 1e6
    lam = C_LIGHT / freq_hz
    psc = args.psc
    rate = U.FS
    _apply_cal(args, "umts:%d" % args.uarfcn)
    if args.spacing > lam / 2 * 1.02:
        C.warn("antenna spacing %.0f mm is more than half a wavelength (%.0f mm) at %.0f MHz - bearings will be "
               "ambiguous. Move the antennas closer." % (args.spacing * 1000, lam / 2 * 1000, freq_mhz))
    label = "3G UARFCN %d PSC %d" % (args.uarfcn, psc)
    C.info("PSC-gated 3G DF: bearing to %s (%.1f MHz) from its own pilot only. Ctrl-C to stop." % (label, freq_mhz))
    U.all_primary_codes()
    try:
        L.RADIO[0] = L.LibRadio(True)
    except Exception as e:                           # noqa: BLE001
        C.warn("keeping the radio open failed (%s) - using bladeRF-cli (slower)" % e)
        L.RADIO[0] = None
    csv = None
    if args.csv:
        path = os.path.expanduser(args.csv)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        new = not os.path.exists(path)
        csv = open(path, "a")
        if new:
            csv.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n")
    bursts_fh = _cell_bursts_writer(args)
    from collections import deque
    hist = deque(maxlen=max(1, args.average))
    secs = max(args.secs, 0.05)                      # at least 4 whole frames
    timing = getattr(args, "timing", False)
    stats = {"t0": time.time(), "readings": 0, "acquired": 0, "notseen": 0, "clone": 0,
             "conf": [], "jitter": [], "last_beat": time.time()}
    try:
        while True:
            t_cap = time.perf_counter()
            raw = L.capture_raw(freq_hz, rate, secs, args.gain, True, args.gain)
            t_cap = time.perf_counter() - t_cap
            t_first = L.CAPTURE_T[0]
            if raw is None:
                time.sleep(0.2)
                continue
            x1 = L._to_iq(raw, 0)
            x2 = L._to_iq(raw, 2)
            stats["readings"] += 1
            t_bear = time.perf_counter()
            peak = float(np.max(np.abs(raw))) / 2048.0 if raw.size else 0.0
            if peak >= 0.95 and args.gain > 0:
                args.gain = max(0.0, args.gain - 6)
                C.info("  clipping - gain down to %g dB" % args.gain)
            elif 0 < peak < 0.08 and args.gain < 60:
                args.gain = min(60.0, args.gain + 6)
                C.info("  weak - gain up to %g dB" % args.gain)
            bs = _umts_bursts(x1, x2, psc, rate, args.spacing, lam, args.cal_phase)
            C.clear_status()
            insts = sorted({b["inst"] for b in bs})
            if not bs:
                stats["notseen"] += 1
                hist.clear()
                C.status("  %s  %s: this PSC not heard in %.0f ms" % (C.now_stamp(), label, secs * 1e3))
            else:
                stats["acquired"] = 1
                if len(insts) > 1:
                    stats["clone"] += 1
                    for i in insts:
                        b_i = [b for b in bs if b["inst"] == i]
                        sc = sum(b["cross"] for b in b_i)
                        dp = (math.atan2(sc.imag, sc.real) - args.cal_phase + math.pi) % (2 * math.pi) - math.pi
                        br_i = math.degrees(math.asin(max(-1.0, min(1.0, dp * lam / (2 * math.pi * args.spacing)))))
                        C.warn("  %s  %s: transmitter #%d at %+.1f deg (%d frames) - TWO cells with this PSC: "
                               "possible clone" % (C.now_stamp(), label, i, br_i, len(b_i)))
                main = [b for b in bs if b["inst"] == insts[0]]
                hist.append((sum(b["cross"] for b in main), sum(b["p1"] for b in main), sum(b["p2"] for b in main)))
                sc = sum(h[0] for h in hist)
                s1 = sum(h[1] for h in hist)
                s2 = sum(h[2] for h in hist)
                mags = sum(abs(h[0]) for h in hist) + 1e-30
                dphi = math.atan2(sc.imag, sc.real) - args.cal_phase
                dphi = (dphi + math.pi) % (2 * math.pi) - math.pi
                br = math.degrees(math.asin(max(-1.0, min(1.0, dphi * lam / (2 * math.pi * args.spacing)))))
                coh = abs(sc) / ((s1 * s2) ** 0.5 + 1e-30)
                r = abs(sc) / mags
                jit = math.degrees((max(0.0, -2.0 * math.log(max(r, 1e-6)))) ** 0.5)
                col = "green" if coh > 0.6 else ("yellow" if coh > 0.3 else "grey")
                print("  %s  %s  bearing %s %s  confidence %.2f  [%d frames, pilot SNR %.0f dB]%s"
                      % (C.now_stamp(), label, C.c("%+5.1f deg" % br, col + "+bold"), _dial(br), coh, len(main),
                         float(np.median([b["snr"] for b in main])),
                         ("  avg %d, jitter +-%.0f deg" % (len(hist), jit)) if len(hist) > 1 else ""), flush=True)
                if csv:
                    csv.write("%s,%s,%.3f,%.2f,%.3f,%.4f\n" % (C.utc_iso(), label, freq_mhz, br, coh, dphi))
                    csv.flush()
                try:
                    _write_umts_bursts(bursts_fh, args.uarfcn, psc, bs, t_first, rate)
                except Exception as e:               # noqa: BLE001
                    C.warn("  could not write the per-frame rows: %s" % e)
                stats["conf"].append(coh)
                if len(hist) > 1:
                    stats["jitter"].append(jit)
            if timing:
                t_bear = time.perf_counter() - t_bear
                C.info("  timing: capture %.0f ms + bearing %.0f ms = %.0f ms/reading (chunk %.0f ms at %.2f Msps)"
                       % (t_cap * 1e3, t_bear * 1e3, (t_cap + t_bear) * 1e3, secs * 1e3, rate / 1e6))
            if time.time() - stats["last_beat"] >= 60:
                stats["last_beat"] = time.time()
                _print_stats(stats, heartbeat=True)
    except KeyboardInterrupt:
        C.clear_status()
        print("")
        _print_stats(stats)
    finally:
        C.ignore_ctrl_c()
        if bursts_fh is not None:
            bursts_fh.close()
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:                        # noqa: BLE001
                pass
            L.RADIO[0] = None
        if csv:
            csv.close()
    return 0


def umts_gated_selftest():
    """Two 3G cells on one UARFCN from two directions (and a clone of the target from a third): the PSC gate must
    give each its own bearing."""
    import umts_phy as U
    import umts_decode as UD
    C.heading("3G PSC-gated DF self-test")
    rng = np.random.default_rng(11)
    f = U.uarfcn_mhz(10612) * 1e6
    lam = C_LIGHT / f
    spacing = 0.06
    frames = 6

    def two(psc, angle, delay, gain):
        x = U.shape(UD.synth_cell(psc, frames, 0, rng, "234", "15", 1, 1))
        x = np.roll(x, delay)
        ph = 2 * math.pi * spacing * math.sin(math.radians(angle)) / lam
        return gain * x, gain * x * np.exp(1j * ph)

    ok = True
    for name, cells, want in (("two cells", [(123, 25.0, 1000, 1.0), (37, -40.0, 9000, 1.0)], {123: [25.0]}),
                              ("clone", [(123, 25.0, 1000, 1.0), (123, -30.0, 30000, 0.8), (37, 0.0, 9000, 1.0)],
                               {123: [25.0, -30.0]})):
        x1 = np.zeros(frames * U.FRAME * U.OS, np.complex64)
        x2 = np.zeros_like(x1)
        for psc, ang, dl, g in cells:
            a, b = two(psc, ang, dl, g)
            x1 += a
            x2 += b
        nz = np.sqrt(np.mean(np.abs(x1) ** 2) * 10 ** (-3 / 10) / 2)          # 3 dB SNR over the band
        x1 = x1 + nz * (rng.standard_normal(len(x1)) + 1j * rng.standard_normal(len(x1)))
        x2 = x2 + nz * (rng.standard_normal(len(x2)) + 1j * rng.standard_normal(len(x2)))
        for psc, angles in want.items():
            bs = _umts_bursts(x1, x2, psc, U.FS, spacing, lam, 0.0)
            got = []
            for i in sorted({b["inst"] for b in bs}):
                sc = sum(b["cross"] for b in bs if b["inst"] == i)
                dp = math.atan2(sc.imag, sc.real)
                got.append(math.degrees(math.asin(max(-1, min(1, dp * lam / (2 * math.pi * spacing))))))
            good = len(got) == len(angles) and all(min(abs(g - a) for g in got) < 4.0 for a in angles)   # other cells on the channel: ~2 deg
            ok &= good
            print("  %s %-9s PSC %d: expected %s, got %s" % (
                C.c("PASS", "green") if good else C.c("FAIL", "red"), name, psc,
                ", ".join("%+.0f" % a for a in angles), ", ".join("%+.1f" % g for g in got) or "nothing"))
    return 0 if ok else 1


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
                         "bandwidth, Cell ID) from this file (lte_decode.py --df-target). With several in the "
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
                    help="follow the modem's handover: poll this file (modem_scan.py --pick writes it) and "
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
        import df_target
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
        import umts_phy as U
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

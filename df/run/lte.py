"""4G PCI-gated DF loop (capture, gate, bearing, output, watch-target switching)."""
import math
import os
import time

import core.common as C
import core.df_target as df_target
import lte.decode as L
from df.bearing import _dial
from df.cal import _apply_cal
from df.consts import CLONE_MIN_COH, CLONE_MIN_FRAC, CRS_MIN_COH, C_LIGHT, LTE_FS, STOP, SWITCH
from df.gate.lte import _cap_rate_for, _cell_instances, _crs_bearing, _enable_fastsync
from df.output import _cell_bursts_writer, _print_stats, _write_cell_bursts


def run_cell_gated(args):
    """PCI-gated LTE DF: a bearing to ONE cell tower (by PCI) on a given EARFCN, separating towers that share the
    frequency - and flagging two towers that share the PCI (a possible clone / fake base station)."""
    _enable_fastsync()                               # vectorised PSS/SSS: ~3 s/bearing -> under 1 s on the mini PC
    import lte.sync as S
    from lte.pci_search import resample_to_lte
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
            from lte.track import IQWriter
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
    import lte.cancel as _K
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

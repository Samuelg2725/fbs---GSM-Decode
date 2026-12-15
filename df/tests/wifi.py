"""Self-tests: Wi-Fi MAC gate and the continuous Wi-Fi stream."""
import math
import os
import time

import numpy as np

from df.consts import C_LIGHT, WIFI_RATE
from df.gate.wifi import _burst_cross, _wifi_bearing, wifi_iq_slice, wifi_target_bursts
from df.run.wifi import run_wifi_stream


def gated_selftest():
    """Two devices on one channel at different angles. The gate must lock to the target and ignore the decoy -
    on 5 GHz (OFDM only) and on 2.4 GHz with the target's beacon in 802.11b (1 Mbps) and a decoy in 802.11g."""
    import wifi.phy as W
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



def stream_selftest(seconds=6.0):
    """Continuous mode without a radio: 2 s of simulated 2.4 GHz air (target beacons in 802.11b every 102.4 ms, a
    decoy's OFDM frames in between) played in real time through the rolling buffer. Every beacon analysed must
    come out once (no duplicates from the block overlap), with the right bearing and ~102.4 ms apart."""
    import tempfile
    import types
    import sdr.iq_stream as Q
    import wifi.phy as W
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

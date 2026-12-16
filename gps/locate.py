#!/usr/bin/env python3
"""Where is it? Cross the true bearings taken from different places to put a transmitter on the map.

Reads ~/field/df_fixes.csv (written by gps/reader.py: each DF reading with the rig's position and heading) for one
target and finds the point that best fits all the bearings. One-blade bearings can be in front of or behind the
antennas; each reading counts for whichever of its two directions fits, so driving past sorts that out by itself.

  python3 gps/locate.py --list                        targets in the fixes file, with counts
  python3 gps/locate.py --target "LTE EARFCN 6300 PCI 21"
  python3 gps/locate.py --target ... --since 30       only the last 30 minutes
  python3 gps/locate.py --selftest                    made-up drive past a made-up mast, no hardware

Writes ~/field/locate.json and ~/field/locate.kml (open the .kml in Google Earth / Google My Maps on a laptop).
Needs bearings from places at least ~100 m apart, ideally from two sides at a wide angle."""
import argparse
import csv
import json
import os
import sys
import time

if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import numpy as np                                   # noqa: E402

import core.common as C                              # noqa: E402
from gps import nav as N                             # noqa: E402

MIN_CONF = 0.3          # ignore readings the DF itself was unsure about
CAP_DEG = 25.0          # a reading further off than this counts as "wrong", not as a huge error (outliers)
MIN_BASELINE_M = 60.0
MAX_FIXES = 1500


def _epoch(utc):
    try:
        return time.mktime(time.strptime(utc[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
    except (ValueError, TypeError):
        return None


def load(path, target=None, since_s=None, min_conf=MIN_CONF):
    """Rows of df_fixes.csv with a true bearing -> list of dicts (optionally one target, only recent)."""
    out = []
    now = time.time()
    try:
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                if target is not None and r.get("target") != target:
                    continue
                try:
                    f = {"utc": r["utc"], "target": r["target"], "lat": float(r["lat"]), "lon": float(r["lon"]),
                         "true": float(r["true_bearing"]),
                         "back": float(r["true_back"]) if r.get("true_back") else None,
                         "conf": float(r["confidence"]) if r.get("confidence") else 1.0}
                except (ValueError, TypeError, KeyError):
                    continue                              # no heading at that moment -> no true bearing
                if f["conf"] < min_conf:
                    continue
                if since_s is not None:
                    e = _epoch(f["utc"])
                    if e is None or now - e > since_s:
                        continue
                out.append(f)
    except OSError:
        pass
    return out


def targets(path):
    n = {}
    try:
        with open(path, newline="") as fh:
            for r in csv.DictReader(fh):
                t = r.get("target") or "?"
                d = n.setdefault(t, {"target": t, "readings": 0, "with_heading": 0, "last": ""})
                d["readings"] += 1
                d["with_heading"] += 1 if r.get("true_bearing") else 0
                d["last"] = max(d["last"], r.get("utc") or "")
    except OSError:
        pass
    return sorted(n.values(), key=lambda d: d["last"], reverse=True)


def _cost(gx, gy, fx, fy, ft, fb, w):
    """Sum over readings of the (capped) angle error squared, for every grid point at once."""
    brg = np.degrees(np.arctan2(gx[:, None] - fx[None, :], gy[:, None] - fy[None, :]))
    e = np.abs((brg - ft[None, :] + 180.0) % 360.0 - 180.0)
    eb = np.abs((brg - fb[None, :] + 180.0) % 360.0 - 180.0)
    e = np.where(np.isnan(eb), e, np.minimum(e, eb))
    e = np.minimum(e, CAP_DEG)
    return (w[None, :] * e * e).sum(axis=1), e


def solve(fixes):
    """Best-fit transmitter position -> dict (lat, lon, r95_m, rms_deg, ...) or {"note": why not}."""
    if len(fixes) < 3:
        return {"n": len(fixes), "note": "not enough readings with a heading yet (%d)" % len(fixes)}
    if len(fixes) > MAX_FIXES:
        step = len(fixes) / float(MAX_FIXES)
        fixes = [fixes[int(i * step)] for i in range(MAX_FIXES)]
    lat0 = float(np.mean([f["lat"] for f in fixes]))
    lon0 = float(np.mean([f["lon"] for f in fixes]))
    xy = np.array([N.enu(lat0, lon0, f["lat"], f["lon"]) for f in fixes])
    fx, fy = xy[:, 0], xy[:, 1]
    ft = np.array([f["true"] for f in fixes])
    fb = np.array([np.nan if f["back"] is None else f["back"] for f in fixes])
    w = np.array([max(0.05, min(1.0, f["conf"])) for f in fixes])
    base = float(np.hypot(fx.max() - fx.min(), fy.max() - fy.min()))
    res = {"n": len(fixes), "baseline_m": round(base), "lat0": lat0, "lon0": lon0}
    if base < MIN_BASELINE_M:
        res["note"] = ("all readings from about the same spot (%.0f m apart) - that gives a direction but no "
                       "distance; take more from another place" % base)
        return res
    # coarse-to-fine grid search: wide enough for a mast several km away
    span = max(8000.0, 6 * base)
    cx, cy = float(fx.mean()), float(fy.mean())
    for _ in range(7):
        g = np.linspace(-span / 2, span / 2, 81)
        gx, gy = np.meshgrid(cx + g, cy + g)
        gx, gy = gx.ravel(), gy.ravel()
        cost, _e = _cost(gx, gy, fx, fy, ft, fb, w)
        k = int(np.argmin(cost))
        cx, cy = float(gx[k]), float(gy[k])
        span /= 4.0
    cost0, e = _cost(np.array([cx]), np.array([cy]), fx, fy, ft, fb, w)
    e = e[0]
    good = e < CAP_DEG
    rms = float(np.sqrt(np.sum(w[good] * e[good] ** 2) / max(1e-9, np.sum(w[good])))) if good.any() else float("nan")
    # 95 % region: where the fit is worse by less than chi-square(2 dof) 6.0, with the angle noise taken from the fit
    sigma = max(2.0, rms if np.isfinite(rms) else CAP_DEG)
    r95 = None
    half = max(50.0, base)
    for _ in range(8):
        g = np.linspace(-half, half, 61)
        gx, gy = np.meshgrid(cx + g, cy + g)
        gx, gy = gx.ravel(), gy.ravel()
        c, _e = _cost(gx, gy, fx, fy, ft, fb, w)
        inside = (c - cost0[0]) / sigma ** 2 <= 6.0
        d = np.hypot(gx[inside] - cx, gy[inside] - cy)
        if not len(d):
            r95 = half / 30.0
            break
        if d.max() < 0.9 * half:
            r95 = float(max(d.max(), half / 30.0))
            break
        half *= 2.5
    # crossing angle: how different the directions to the answer are (all from one side = poor fix)
    to = np.sort(np.degrees(np.arctan2(cx - fx, cy - fy)) % 360.0)
    gaps = np.diff(np.concatenate([to, to[:1] + 360.0]))
    spread = float(min(180.0, 360.0 - gaps.max()))
    lat, lon = N.latlon(lat0, lon0, cx, cy)
    last = fixes[-1]
    res.update({"lat": round(lat, 6), "lon": round(lon, 6), "rms_deg": round(rms, 1),
                "used": int(good.sum()), "outliers": int((~good).sum()),
                "r95_m": None if r95 is None else round(r95),
                "crossing_deg": round(spread), "from_rig_m": round(N.distance(last["lat"], last["lon"], lat, lon)),
                "from_rig_deg": round(N.bearing_to(last["lat"], last["lon"], lat, lon), 1)})
    if r95 is None:
        res["note"] = "the readings do not pin it down yet - take bearings from places further apart"
    elif spread < 15:
        res["note"] = "all bearings cross at a narrow angle - drive round to another side to firm it up"
    else:
        res["note"] = "ok"
    return res


def kml(res, fixes, target):
    """A small KML: the answer, its 95 % circle, the rig's track and a few bearing lines."""
    pts = []
    if res.get("lat") is not None:
        pts.append("<Placemark><name>%s (best fit)</name><Point><coordinates>%.7f,%.7f,0</coordinates></Point>"
                   "</Placemark>" % (target, res["lon"], res["lat"]))
        if res.get("r95_m"):
            ring = [N.destination(res["lat"], res["lon"], a, res["r95_m"]) for a in range(0, 361, 10)]
            pts.append("<Placemark><name>95%% area (%d m)</name><LineString><coordinates>%s</coordinates></LineString>"
                       "</Placemark>" % (res["r95_m"], " ".join("%.7f,%.7f,0" % (b, a) for a, b in ring)))
    if fixes:
        pts.append("<Placemark><name>rig track</name><LineString><coordinates>%s</coordinates></LineString>"
                   "</Placemark>" % " ".join("%.7f,%.7f,0" % (f["lon"], f["lat"]) for f in fixes))
        ln = max(500.0, 1.5 * (res.get("from_rig_m") or 2000))
        step = max(1, len(fixes) // 40)
        for f in fixes[::step]:
            a, b = N.destination(f["lat"], f["lon"], f["true"], ln)
            pts.append("<Placemark><name>%s %.0f deg</name><LineString><coordinates>%.7f,%.7f,0 %.7f,%.7f,0"
                       "</coordinates></LineString></Placemark>" % (f["utc"][11:19], f["true"], f["lon"], f["lat"],
                                                                     b, a))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            "<name>%s</name>%s</Document></kml>\n" % (target, "".join(pts)))


def locate(field, target, since_min=None, write=True):
    fixes = load(os.path.join(field, N.FIXES), target, None if since_min is None else since_min * 60)
    res = solve(fixes)
    res["target"] = target
    res["utc"] = C.utc_iso()
    step = max(1, len(fixes) // 300)
    res["fixes"] = [{"lat": f["lat"], "lon": f["lon"], "true": f["true"], "back": f["back"]} for f in fixes[::step]]
    if write:
        try:
            os.makedirs(field, exist_ok=True)
            with open(os.path.join(field, "locate.json"), "w") as fh:
                json.dump(res, fh)
            with open(os.path.join(field, "locate.kml"), "w") as fh:
                fh.write(kml(res, fixes, target))
        except OSError:
            pass
    return res


def report(res):
    C.heading("Where is %s" % res.get("target"))
    print("  readings used: %d   from places up to %s m apart" % (res.get("n", 0), res.get("baseline_m", "?")))
    if res.get("lat") is not None:
        print("  best fit:      %.6f, %.6f" % (res["lat"], res["lon"]))
        print("  95%% area:      %s" % ("within %d m" % res["r95_m"] if res.get("r95_m") else "too wide to say"))
        print("  bearing fit:   %.1f deg rms (%d readings, %d ignored as wrong)" % (res["rms_deg"], res["used"],
                                                                                   res["outliers"]))
        print("  crossing:      %d deg   from the rig now: %d m at %.0f deg" % (res["crossing_deg"], res["from_rig_m"],
                                                                             res["from_rig_deg"]))
        print("  map:           https://www.google.com/maps?q=%.6f,%.6f  (or open ~/field/locate.kml)" % (
            res["lat"], res["lon"]))
    print("  " + res.get("note", ""))


# ------------------------------------------------------------------------------------------- self-test
def fake_drive(mast, start, n=120, noise=3.0, ambiguous=True, heading_noise=1.0, seed=1, wrong=0.05):
    """A drive along a bent road past a mast: rows like df_fixes.csv, with noise and some plain wrong readings."""
    rng = np.random.default_rng(seed)
    rows = []
    lat, lon = start
    hdg = 70.0
    for i in range(n):
        if i == n // 2:
            hdg = 160.0                                       # turn the corner
        lat, lon = N.destination(lat, lon, hdg, 25.0)
        true = N.bearing_to(lat, lon, mast[0], mast[1])
        h = hdg + rng.normal(0, heading_noise)
        rel = N.wrap180(true - h)                             # what an array (0..360) would read, relative
        if ambiguous:                                         # the 2-antenna reading: folded into -90..+90
            rel = rel if abs(rel) <= 90 else N.wrap180(180 - rel)
        rel += rng.normal(0, noise)
        if rng.random() < wrong:
            rel = rng.uniform(-90, 90)
        t, b = N.true_bearings(rel, h, 0.0, ambiguous)
        rows.append({"utc": C.utc_iso(time.time() - (n - i)), "target": "test", "lat": lat, "lon": lon, "true": t,
                     "back": b, "conf": 0.8})
    return rows


def selftest():
    C.heading("Locate self-test")
    ok = True
    mast = (51.5079, -0.0877)
    for amb in (False, True):
        fx = fake_drive(mast, (51.4990, -0.1050), ambiguous=amb)
        res = solve(fx)
        err = N.distance(res["lat"], res["lon"], *mast) if res.get("lat") is not None else 1e9
        good = err < 150 and res.get("r95_m") is not None and err <= max(res["r95_m"], 60) * 1.5
        ok &= good
        print("  %s %s: off by %.0f m (95%% area %s m, rms %.1f deg, %d wrong readings ignored)" % (
            "PASS" if good else "FAIL", "one blade (front/back)" if amb else "array (360)", err, res.get("r95_m"),
            res.get("rms_deg", float("nan")), res.get("outliers", -1)))
    one = [dict(f, lat=51.5, lon=-0.1) for f in fake_drive(mast, (51.4990, -0.1050))]
    res = solve(one)
    good = res.get("lat") is None and "same spot" in res.get("note", "")
    ok &= good
    print("  %s all from one spot -> %s" % ("PASS" if good else "FAIL", res.get("note")))
    print("locate self-test %s" % ("passed" if ok else "FAILED"))
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", help="target name exactly as in df_fixes.csv (see --list); default: the newest")
    ap.add_argument("--since", type=float, help="only readings from the last N minutes")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return 0 if selftest() else 1
    field = C.field_dir()
    ts = targets(os.path.join(field, N.FIXES))
    if args.list or not ts:
        if not ts:
            C.warn("no readings in %s yet - run the GPS and a DF tool together" % os.path.join(field, N.FIXES))
        for t in ts:
            print("  %-40s %6d readings  %6d with a heading  last %s" % (t["target"], t["readings"],
                                                                        t["with_heading"], t["last"]))
        return 0
    report(locate(field, args.target or ts[0]["target"], args.since))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""GPS + heading from the SparkFun ZED-F9R (USB-C into the mini PC), and a position on every DF reading.

Runs all the time (the dashboard starts it when the board is plugged in):
  * finds the u-blox on USB (/dev/serial/by-id/*u-blox*, or a ttyACM with vendor 1546) - waits if it is not there
  * switches on the UBX messages it needs (position, fused heading, sensor-fusion status) - kept until the
    board's battery runs down; nothing is written to its flash
  * ~/field/gps.json     latest position, fix, heading and where the heading came from (once a second)
  * ~/field/gps_track.csv the rig's track (every second while moving, every 10 s parked)
  * ~/field/df_fixes.csv every new DF reading (df.csv from one blade, array_df.csv from the array) with the
    rig's position and heading at that moment and the TRUE bearing (compass) - what gps/locate.py crosses

Heading, best first: the F9R's fused heading (IMU + GNSS, also when parked, once it has been driven a little to
calibrate), else the direction of travel while moving, else one typed in on the DF page.

  python3 gps/reader.py                 the real board
  python3 gps/reader.py --sim           a made-up drive (no hardware) - the dashboard and locate work on it
  python3 gps/reader.py --selftest      checks the message decoding, heading choice and DF tagging"""
import argparse
import collections
import glob
import json
import os
import select
import sys
import time

if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

import core.common as C                              # noqa: E402
from gps import nav as N                             # noqa: E402
from gps import ublox as U                           # noqa: E402

UBLOX_VENDOR = "1546"


def find_port():
    """The ZED-F9R's serial device, or None."""
    for p in sorted(glob.glob("/dev/serial/by-id/*u-blox*") + glob.glob("/dev/serial/by-id/*U-Blox*")):
        return os.path.realpath(p)
    for tty in sorted(glob.glob("/sys/class/tty/ttyACM*")):
        dev = os.path.realpath(os.path.join(tty, "device"))
        for up in (dev, os.path.dirname(dev)):
            try:
                with open(os.path.join(up, "idVendor")) as fh:
                    if fh.read().strip() == UBLOX_VENDOR:
                        return "/dev/" + os.path.basename(tty)
            except OSError:
                continue
    return None


def open_port(path):
    import termios
    import tty
    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        tty.setraw(fd)
        a = termios.tcgetattr(fd)
        a[4] = a[5] = termios.B115200                    # ignored by USB, needed on a real UART
        termios.tcsetattr(fd, termios.TCSANOW, a)
    except termios.error:
        pass
    return fd


def _epoch(utc):
    try:
        return time.mktime(time.strptime(utc.rstrip("Z")[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
    except (ValueError, TypeError, AttributeError):
        return None


class Tracker(object):
    """Holds what the board said, picks the heading, keeps 10 minutes of history and tags DF readings."""

    def __init__(self, field):
        self.field = field
        self.pvt = None
        self.att = None
        self.fusion = None
        self.nmea = {}
        self.ubx_seen = False
        self.hist = collections.deque(maxlen=6000)        # (t, lat, lon, h_acc, speed, heading, src)
        self.config = {}
        self.port = None
        self.connected = False
        self.err = ""
        self.clock_off = None
        self.logged = 0
        self.last_target = ""
        self.last_track = 0.0
        self.tails = {}
        self.settings = N.gps_settings(field)
        self.t_settings = 0.0

    # ---- incoming messages
    def on(self, m, now):
        t = m["type"]
        if t == "PVT":
            self.ubx_seen = True
            self.pvt = m
            if m.get("epoch") is not None:
                e = m["epoch"]
                if (m.get("fix") or 0) >= 2:
                    self.clock_off = round(now - e, 2) if self.clock_off is None else round(
                        0.8 * self.clock_off + 0.2 * (now - e), 2)
            self._push(now)
        elif t == "ATT":
            self.att = m
        elif t == "ESF":
            self.fusion = m["fusion"]
        elif t in ("ACK", "NAK"):
            for name, key, _v, _s in U.CONFIG:
                if self.config.get(name) == "sent" and m["of"] == U.CFG_VALSET:
                    self.config[name] = "ok" if t == "ACK" else "refused"
                    break
        elif t in ("GGA", "RMC") and not self.ubx_seen:
            self.nmea[t] = m
            if t == "GGA":
                g, r = self.nmea.get("GGA") or {}, self.nmea.get("RMC") or {}
                self.pvt = {"type": "PVT", "fix": 3 if g.get("quality") else 0, "fix_ok": bool(g.get("quality")),
                            "sats": g.get("sats"), "lat": g.get("lat"), "lon": g.get("lon"), "alt_m": g.get("alt_m"),
                            "h_acc_m": None if g.get("hdop") is None else round(g["hdop"] * 2.5, 1),
                            "speed_mps": r.get("speed_mps") or 0.0, "head_mot": r.get("course") or 0.0,
                            "head_acc": None, "head_veh": 0.0, "head_veh_ok": False, "nmea": True}
                self._push(now)

    def heading(self):
        if now_settings_due(self):
            self.settings = N.gps_settings(self.field)
        return N.pick_heading(self.pvt, self.att if self.fusion == 1 else None, self.fusion,
                              self.settings.get("manual_heading"))

    def _push(self, now):
        p = self.pvt
        if not p or not p.get("fix_ok") or p.get("lat") is None:
            return
        h, src, _acc = self.heading()
        self.hist.append((now, p["lat"], p["lon"], p.get("h_acc_m"), p.get("speed_mps") or 0.0, h, src))

    def at(self, t):
        """Where the rig was at time t (interpolated between fixes) -> tuple like hist rows, or None."""
        if not self.hist:
            return None
        if t >= self.hist[-1][0]:
            return self.hist[-1] if t - self.hist[-1][0] <= 3.0 else None
        if t < self.hist[0][0] - 1.0:
            return None
        lo = None
        for row in reversed(self.hist):
            if row[0] <= t:
                lo = row
                break
            hi = row
        if lo is None:
            return self.hist[0]
        if hi[0] - lo[0] > 5.0:
            return lo if t - lo[0] <= 1.5 else None
        f = (t - lo[0]) / max(1e-6, hi[0] - lo[0])
        h = lo[5]
        if lo[5] is not None and hi[5] is not None:
            h = N.wrap360(lo[5] + f * N.wrap180(hi[5] - lo[5]))
        return (t, lo[1] + f * (hi[1] - lo[1]), lo[2] + f * (hi[2] - lo[2]), lo[3], lo[4] + f * (hi[4] - lo[4]),
                h, lo[6])

    # ---- DF readings -> df_fixes.csv
    def _tail(self, name):
        """New complete lines of a CSV since last time (starts at the end: old readings are not re-tagged)."""
        path = os.path.join(self.field, name)
        try:
            size = os.path.getsize(path)
        except OSError:
            self.tails.pop(name, None)
            return []
        pos = self.tails.get(name)
        if pos is None or size < pos:
            self.tails[name] = size if pos is None else 0
            if pos is None:
                return []
            pos = 0
        if size == pos:
            return []
        with open(path, "rb") as fh:
            fh.seek(pos)
            data = fh.read(size - pos)
        cut = data.rfind(b"\n")
        if cut < 0:
            return []
        self.tails[name] = pos + cut + 1
        return data[:cut].decode("utf-8", "replace").splitlines()

    def tag_df(self):
        rows = []
        for line in self._tail("df.csv"):                 # utc,target,mhz,bearing_deg,confidence,dphi_rad
            f = line.split(",")
            if len(f) < 5 or f[0] == "utc":
                continue
            try:
                rows.append((f[0], f[1], "df", float(f[3]), float(f[4]), True))
            except ValueError:
                continue
        for line in self._tail("array_df.csv"):           # utc,target,mhz,instance,bearing_deg,confidence,...
            f = line.split(",")
            if len(f) < 6 or f[0] == "utc":
                continue
            try:
                tgt = f[1] + ("" if f[3] in ("", "1", "#1") else " [%s]" % f[3])
                rows.append((f[0], tgt, "array", float(f[4]), float(f[5]), False))
            except ValueError:
                continue
        if not rows:
            return 0
        path = os.path.join(self.field, N.FIXES)
        new = not os.path.exists(path)
        n = 0
        with open(path, "a") as fh:
            if new:
                fh.write(N.FIX_HDR)
            for utc, tgt, src, rel, conf, amb in rows:
                t = _epoch(utc)
                where = self.at(t + 0.5) if t is not None else None          # df.csv stamps are whole seconds
                if where is None:
                    continue
                off = float(self.settings.get("df_offset" if amb else "array_offset") or 0.0)
                tb, bb = N.true_bearings(rel, where[5], off, amb)
                fh.write("%s,%s,%s,%.7f,%.7f,%s,%.1f,%s,%s,%.1f,%.2f,%s,%s,%.3f\n" % (
                    utc.rstrip("Z"), tgt.replace(",", " "), src, where[1], where[2],
                    "" if where[3] is None else "%.1f" % where[3], where[4],
                    "" if where[5] is None else "%.1f" % where[5], where[6].split(" ")[0], off, rel,
                    "" if tb is None else "%.1f" % tb, "" if bb is None else "%.1f" % bb, conf))
                n += 1
                self.last_target = tgt
        self.logged += n
        return n

    # ---- outputs
    def state(self, now, sim=False):
        p = self.pvt or {}
        h, src, acc = self.heading()
        return {"t": now, "utc": C.utc_iso(now), "port": self.port, "connected": self.connected, "err": self.err,
                "sim": sim, "ubx": self.ubx_seen, "nmea_only": bool(p.get("nmea")),
                "fix": p.get("fix"), "fix_name": U.FIX_NAMES.get(p.get("fix"), "-"), "fix_ok": bool(p.get("fix_ok")),
                "sats": p.get("sats"), "lat": p.get("lat"), "lon": p.get("lon"), "alt_m": p.get("alt_m"),
                "h_acc_m": p.get("h_acc_m"), "speed_mps": p.get("speed_mps"),
                "heading": None if h is None else round(h, 1), "heading_src": src,
                "heading_acc": None if acc is None else round(acc, 1),
                "course": p.get("head_mot"), "fusion": self.fusion,
                "fusion_name": U.FUSION_NAMES.get(self.fusion, "no sensor-fusion report"),
                "config": self.config, "clock_offset_s": self.clock_off, "fixes_logged": self.logged,
                "last_target": self.last_target, "settings": {k: self.settings.get(k) for k in
                                                              ("df_offset", "array_offset", "manual_heading")}}

    def write(self, now, sim=False):
        st = self.state(now, sim)
        tmp = os.path.join(self.field, N.STATE + ".tmp")
        with open(tmp, "w") as fh:
            json.dump(st, fh)
        os.replace(tmp, os.path.join(self.field, N.STATE))
        p = self.pvt or {}
        moving = (p.get("speed_mps") or 0) >= N.MOVING_MPS
        if p.get("fix_ok") and now - self.last_track >= (1.0 if moving else 10.0):
            self.last_track = now
            path = os.path.join(self.field, "gps_track.csv")
            new = not os.path.exists(path)
            with open(path, "a") as fh:
                if new:
                    fh.write("utc,lat,lon,alt_m,h_acc_m,speed_mps,heading_deg,heading_src,sats,fix\n")
                fh.write("%s,%.7f,%.7f,%s,%s,%.1f,%s,%s,%s,%s\n" % (
                    st["utc"], p["lat"], p["lon"], p.get("alt_m"), p.get("h_acc_m"), p.get("speed_mps") or 0,
                    "" if st["heading"] is None else st["heading"], (st["heading_src"] or "").split(" ")[0],
                    p.get("sats"), p.get("fix")))
        return st


def now_settings_due(tr):
    if time.time() - tr.t_settings >= 3.0:
        tr.t_settings = time.time()
        return True
    return False


# ------------------------------------------------------------------------------------------- simulation
class SimBoard(object):
    """A made-up drive (round a block in central London) as raw UBX bytes, so the real parsing path runs.
    Fusion comes on after 20 s, as the real board does once it has moved."""

    def __init__(self, t0=None):
        self.t0 = t0 or time.time()
        self.lat, self.lon = 51.5000, -0.1000
        self.hdg = 60.0
        self.last = self.t0

    def read(self, now):
        dt = now - self.last
        if dt < 1.0:
            return b""
        self.last = now
        el = now - self.t0
        speed = 0.0 if (el % 120) > 100 else 9.0              # park for 20 s every 2 minutes
        if int(el) % 60 == 0:
            self.hdg = N.wrap360(self.hdg + 90)
        self.lat, self.lon = N.destination(self.lat, self.lon, self.hdg, speed * dt)
        g = time.gmtime(now)
        out = U.make_pvt(self.lat, self.lon, speed=speed, head_mot=self.hdg if speed else 0.0, head_veh=self.hdg,
                         head_veh_ok=el > 20, utc=g[:6],
                         nano=int((now % 1) * 1e9))
        out += U.make_att(self.hdg, acc=1.5) + U.make_esf(1 if el > 20 else 0)
        out += U.make_nmea("GNGGA,120000.00,5130.00000,N,00006.00000,W,1,14,0.8,45.0,M,47.0,M,,")
        return out


# ------------------------------------------------------------------------------------------- main loop
def run(args):
    field = C.field_dir()
    os.makedirs(field, exist_ok=True)
    tr = Tracker(field)
    parser = U.Parser()
    sim = SimBoard() if args.sim else None
    fd = None
    t_write = 0.0
    t_look = 0.0
    C.info("GPS reader: %s -> %s" % ("simulated drive" if sim else "ZED-F9R on USB", os.path.join(field, N.STATE)))
    try:
        while True:
            now = time.time()
            if sim:
                tr.connected, tr.port = True, "sim"
                for m in parser.feed(sim.read(now)):
                    tr.on(m, now)
                time.sleep(0.2)
            else:
                if fd is None and now - t_look >= 3.0:
                    t_look = now
                    port = args.port or find_port()
                    if port is None:
                        tr.connected, tr.err = False, "ZED-F9R not found on USB"
                    else:
                        try:
                            fd = open_port(port)
                            tr.port, tr.connected, tr.err = port, True, ""
                            C.info("opened %s" % port)
                            if not args.no_config:
                                for name, key, val, size in U.CONFIG:
                                    os.write(fd, U.valset(key, val, size))
                                    tr.config[name] = "sent"
                                    time.sleep(0.1)
                        except OSError as e:
                            fd = None
                            tr.connected = False
                            tr.err = "cannot open %s: %s%s" % (port, e.strerror,
                                                                " (run the dashboard with sudo, or add the user to "
                                                                "the dialout group)" if e.errno == 13 else "")
                if fd is not None:
                    try:
                        r, _w, _x = select.select([fd], [], [], 0.3)
                        data = os.read(fd, 4096) if r else b""
                        if r and not data:
                            raise OSError(5, "unplugged")
                    except OSError as e:
                        C.warn("lost the GPS (%s) - looking for it again" % (e.strerror or e))
                        os.close(fd)
                        fd = None
                        tr.connected, tr.err = False, "unplugged"
                        data = b""
                    for m in parser.feed(data):
                        tr.on(m, time.time())
                else:
                    time.sleep(0.5)
            if now - t_write >= 1.0:
                t_write = now
                tr.tag_df()
                st = tr.write(now, sim=bool(sim))
                if args.verbose or int(now) % 10 == 0:
                    print("  %s  %s  %s sats  %s  heading %s (%s)  %d DF readings tagged" % (
                        C.now_stamp(), st["fix_name"], st["sats"],
                        "%.6f, %.6f" % (st["lat"], st["lon"]) if st["lat"] is not None else "no position",
                        "-" if st["heading"] is None else "%.0f" % st["heading"], st["heading_src"],
                        st["fixes_logged"]), flush=True)
    except KeyboardInterrupt:
        print()
    finally:
        if fd is not None:
            os.close(fd)
    C.info("GPS reader stopped: %d DF readings tagged with a position" % tr.logged)
    return 0


# ------------------------------------------------------------------------------------------- self-test
def selftest():
    import tempfile
    C.heading("GPS self-test")
    ok = True

    def check(name, cond, extra=""):
        nonlocal ok
        ok &= bool(cond)
        print("  %s %s %s" % ("PASS" if cond else "FAIL", name, extra))

    p = U.Parser()
    raw = (b"junk" + U.make_pvt(51.501234, -0.123456, speed=12.5, head_mot=271.25, head_veh=270.5, head_veh_ok=True)
           + U.make_att(270.75, 0.8) + U.make_esf(1)
           + U.make_nmea("GNGGA,123519.00,5130.00000,N,00007.50000,W,1,08,0.9,45.4,M,46.9,M,,")
           + U.make_nmea("GNRMC,123519.00,A,5130.00000,N,00007.50000,W,10.0,084.4,161226,,,A")
           + b"$GNGGA,bad*00\r\n" + U.ubx(0x05, 0x01, b"\x06\x8a"))
    msgs = []
    for i in range(0, len(raw), 7):                       # arrives in small pieces, as from a port
        msgs += p.feed(raw[i:i + 7])
    kinds = [m["type"] for m in msgs]
    check("decodes UBX + NMEA split across reads", kinds == ["PVT", "ATT", "ESF", "GGA", "RMC", "ACK"], kinds)
    pvt = msgs[0]
    check("NAV-PVT position / speed / headings", abs(pvt["lat"] - 51.501234) < 1e-6 and abs(pvt["lon"] + 0.123456)
          < 1e-6 and abs(pvt["speed_mps"] - 12.5) < 1e-3 and abs(pvt["head_mot"] - 271.25) < 1e-4
          and pvt["head_veh_ok"], "%.6f %.6f" % (pvt["lat"], pvt["lon"]))
    gga = msgs[3]
    check("NMEA GGA (51 30.0 N, 0 07.5 W)", abs(gga["lat"] - 51.5) < 1e-9 and abs(gga["lon"] + 0.125) < 1e-9)
    check("bad NMEA checksum dropped", p.bad >= 1)
    h = N.pick_heading(pvt, msgs[1], 1)
    check("fused heading preferred (NAV-ATT)", h[1] == "fused" and abs(h[0] - 270.75) < 1e-6, h)
    h = N.pick_heading(pvt, None, 0)
    check("no fusion yet, moving -> course over ground", h[1] == "course" and abs(h[0] - 271.25) < 1e-6, h)
    still = dict(pvt, speed_mps=0.2)
    h = N.pick_heading(still, None, 0, manual="")
    check("parked, no fusion -> no heading", h[0] is None, h[1])
    h = N.pick_heading(still, None, 0, manual=45)
    check("parked -> typed-in heading", h == (45.0, "manual", None), h)
    t, b = N.true_bearings(30.0, 90.0, 0.0, True)
    check("one blade: true + mirror", (t, b) == (120.0, 240.0), (t, b))
    t, b = N.true_bearings(-170.0, 350.0, 10.0, False)
    check("array: true, no mirror", (t, b) == (190.0, None), (t, b))
    msg = U.valset(0x20910009, 1, 1)
    check("CFG-VALSET frame + checksum", msg[:4] == b"\xb5\x62\x06\x8a" and U.checksum(msg[2:-2]) == msg[-2:]
          and len(msg) == 8 + 9)

    # tagging DF readings: a fake field folder, a rig heading east at 10 m/s, one blade and array readings
    field = tempfile.mkdtemp(prefix="gpstest")
    with open(os.path.join(field, "dash_settings.json"), "w") as fh:
        json.dump({"gps": {"df_offset": 0, "array_offset": 90}}, fh)
    tr = Tracker(field)
    tr.settings = N.gps_settings(field)
    with open(os.path.join(field, "df.csv"), "w") as fh:
        fh.write("utc,target,mhz,bearing_deg,confidence,dphi_rad\n" + "%s,OLD,1,1,1,0\n" % C.utc_iso(1e9))
    with open(os.path.join(field, "array_df.csv"), "w") as fh:
        fh.write("utc,target,mhz,instance,bearing_deg,confidence,second_deg,second_db,bursts,method,geometry,"
                 "spacing_m\n")
    tr.tag_df()                                            # starts at the end: OLD is never tagged
    t0 = float(int(time.time())) - 20
    lat, lon = 51.5, -0.1
    for i in range(21):
        tr.on({"type": "PVT", "fix": 3, "fix_ok": True, "sats": 12, "lat": lat, "lon": lon, "alt_m": 10,
               "h_acc_m": 1.0, "speed_mps": 10.0, "head_mot": 90.0, "head_acc": 1.0, "head_veh": 0,
               "head_veh_ok": False}, t0 + i)
        lat, lon = N.destination(lat, lon, 90.0, 10.0)
    with open(os.path.join(field, "df.csv"), "a") as fh:
        fh.write("%s,LTE EARFCN 6300 PCI 21,1842.5,25.00,0.900,0.1\n" % C.utc_iso(t0 + 10))
        fh.write("%s,LTE EARFCN 6300 PCI 21,1842.5,-10.00,0.800,0.1\n" % C.utc_iso(t0 - 600))   # no GPS then
    with open(os.path.join(field, "array_df.csv"), "a") as fh:
        fh.write("%sZ,4G EARFCN 6300 PCI 21,1842.500,#1,200.0,0.95,,,40,music,square,0.05\n" % C.utc_iso(t0 + 15))
    n = tr.tag_df()
    import csv as _csv
    with open(os.path.join(field, N.FIXES)) as fh:
        rows = list(_csv.DictReader(fh))
    check("DF readings tagged (one skipped: no GPS at that time, old one never)", n == 2 and len(rows) == 2, n)
    if len(rows) == 2:
        r0, r1 = rows
        check("one blade -> true 115, mirror 245", r0["true_bearing"] == "115.0" and r0["true_back"] == "245.0",
              (r0["true_bearing"], r0["true_back"]))
        exp = N.destination(51.5, -0.1, 90.0, 105.0)
        check("position interpolated to the reading's time", N.distance(float(r0["lat"]), float(r0["lon"]), *exp)
              < 2.0, "%.1f m off" % N.distance(float(r0["lat"]), float(r0["lon"]), *exp))
        check("array -> 90 + 90 offset + 200 = 20", r1["true_bearing"] == "20.0" and r1["true_back"] == "",
              r1["true_bearing"])
    st = tr.write(t0 + 20)
    check("state written", os.path.exists(os.path.join(field, N.STATE)) and st["heading_src"] == "course"
          and os.path.exists(os.path.join(field, "gps_track.csv")))
    print("GPS self-test %s" % ("passed" if ok else "FAILED"))
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", help="serial device (default: find the u-blox on USB)")
    ap.add_argument("--no-config", action="store_true", help="do not send any configuration to the board")
    ap.add_argument("--sim", action="store_true", help="a made-up drive, no hardware")
    ap.add_argument("--verbose", action="store_true", help="a line every second (default every 10 s)")
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return 0 if selftest() else 1
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

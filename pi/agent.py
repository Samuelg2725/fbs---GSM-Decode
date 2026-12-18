#!/usr/bin/env python3
"""Modem box agent: runs the modems on a Raspberry Pi (or any small Linux box) and serves what they hear to the
mini PC that has the BladeRF. The mini PC's dashboard pulls from it every ~2 s and shows the modems as if they
were plugged into it (Modems page, Cells, Targets, auto-DF all work the same).

  sudo python3 pi/agent.py                 # serve on port 8010; the modems stay off until you start them
  sudo python3 pi/agent.py --start         # also start the modems that have a role straight away

Install it to start at boot (and set the Pi's address and clock):  sudo sh setup/pi.sh
Roles, USB binding and UK bands are kept in ~/field/dash_settings.json on the Pi (set from the mini PC's
Modems page). The modems' self-heal and the watchdog run here, so a modem keeps going if the link drops.

What it serves (JSON, GET):
  /agent/status                      modems (role, running, last line...), host, clock, uptime, versions
  /agent/file?name=N&offset=O        new lines of modem_cells.csv / modem5g_cells.csv from byte O (-1 = the tail)
  /agent/target                      df_target.json (the 4G modem's DF pick) with its mtime
  /agent/log?job=m_calyx1&n=200      a modem's output
and POST /agent/modem {slot, role, usb, uk, action}, /agent/modems {action: start|stop} and /agent/plan (the
modems' target plan, modems/plan.py - written to ~/field/modem_plan.json, which the scans read every pass).
"""
import argparse
import json
import os
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 pi/agent.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C          # noqa: E402
import dashboard.api as W           # noqa: E402
import dashboard.state as S         # noqa: E402
import modems.plan as MP            # noqa: E402
from dashboard.supervisor import Supervisor, kill_leftovers   # noqa: E402  (runs the modem jobs)

VERSION = 1
FILES = {"modem_cells.csv", "modem5g_cells.csv"}
MAX_CHUNK = 256 * 1024
T_START = time.time()


def file_chunk(path, offset):
    """-> {size, offset, next, data, header, reset}. Whole lines only, never the header line; offset -1 = the
    last ~200 kB. If the file got shorter than `offset` (cleared / replaced) it starts again with reset=True."""
    try:
        size = os.path.getsize(path)
    except OSError:
        return {"size": 0, "offset": 0, "next": 0, "data": "", "header": "", "reset": False, "missing": True}
    with open(path, "rb") as fh:
        hb = fh.readline()
        body0 = len(hb)                                  # first byte after the header
        reset, mid_line = False, False
        if offset is None or offset < 0:
            offset = max(body0, size - 200 * 1024)
            mid_line = offset > body0
        elif offset > size:
            offset, reset = body0, True
        offset = max(offset, body0)
        fh.seek(offset)
        raw = fh.read(MAX_CHUNK)
    if mid_line:                                         # the tail starts inside a line: skip to the next one
        nl = raw.find(b"\n")
        offset += nl + 1 if nl >= 0 else len(raw)
        raw = raw[nl + 1:] if nl >= 0 else b""
    last = raw.rfind(b"\n")
    raw = raw[:last + 1] if last >= 0 else b""
    return {"size": size, "offset": offset, "next": offset + len(raw), "data": raw.decode(errors="replace"),
            "header": hb.decode(errors="replace").rstrip("\n"), "reset": reset}


class Agent(object):
    def __init__(self, field):
        self.field = field
        S.FIELD_DIR = field
        self.sup = Supervisor(field, 0.18)

    def status(self):
        st = W.modems_state(self.sup)
        jobs = self.sup.status()
        return {"agent": VERSION, "host": socket.gethostname(), "time": time.time(), "uptime": time.time() - T_START,
                "modems": st, "jobs": {k: v for k, v in jobs.items() if k.startswith("m_")},
                "load": os.getloadavg(), "temp": _cpu_temp(), "cpu": _cpu_pct(), "watch": sorted(W.WATCH["want"]),
                "auto": W.AUTO["log"][-10:], "heal": W.heal_state(), "throttled": _throttled(),
                "plan": MP.describe(MP.read(os.path.join(self.field, "modem_plan.json")))}

    def post(self, path, b):
        if path == "modem":
            return W.post(self.sup, "modem", b)
        if path == "modems":
            return W.post(self.sup, "modems", b)
        if path == "settings":
            return W.post(self.sup, "settings", {k: v for k, v in b.items() if k in ("modems", "region", "heal")})
        if path == "plan":                               # what the modems should scan for the targets
            MP.write(os.path.join(self.field, "modem_plan.json"), b if isinstance(b, dict) else {"off": True})
            return {"msg": "plan saved"}
        return {"msg": "unknown request"}


_THR = [0.0, None]


def _throttled():
    """The Pi's power / heat flags from `vcgencmd get_throttled` (bit 0 under-voltage now, bit 16 since boot,
    bit 2 throttled now, bit 18 since boot) -> int, or None. Read at most every 10 s."""
    if time.time() - _THR[0] < 10:
        return _THR[1]
    _THR[0] = time.time()
    try:
        import subprocess
        out = subprocess.run(["vcgencmd", "get_throttled"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             text=True, timeout=3).stdout
        _THR[1] = int(out.strip().split("=")[1], 16)
    except Exception:                                    # noqa: BLE001 - not a Pi, or no vcgencmd
        _THR[1] = None
    return _THR[1]


_CPU_PREV = [None]


def _cpu_pct():
    """Whole-Pi CPU % since the last status call (the mini PC asks every couple of seconds)."""
    try:
        v = [int(x) for x in open("/proc/stat").readline().split()[1:8]]
    except (OSError, ValueError):
        return None
    busy, total = sum(v) - v[3] - v[4], sum(v)
    prev, _CPU_PREV[0] = _CPU_PREV[0], (busy, total)
    if not prev or total <= prev[1]:
        return None
    return round(100.0 * (busy - prev[0]) / (total - prev[1]), 1)


def _cpu_temp():
    try:
        return int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0
    except (OSError, ValueError):
        return None


class Handler(BaseHTTPRequestHandler):
    agent = None

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        a = self.agent
        try:
            if u.path == "/agent/status":
                return self._send(200, a.status())
            if u.path == "/agent/file":
                name = (q.get("name") or [""])[0]
                if name not in FILES:
                    return self._send(404, {"error": "unknown file"})
                off = int((q.get("offset") or ["-1"])[0])
                return self._send(200, file_chunk(os.path.join(a.field, name), off))
            if u.path == "/agent/target":
                p = a.sup.auto_target
                try:
                    return self._send(200, {"mtime": os.path.getmtime(p), "text": open(p).read()})
                except OSError:
                    return self._send(200, {"mtime": None, "text": ""})
            if u.path == "/agent/log":
                job = (q.get("job") or [""])[0]
                n = int((q.get("n") or ["200"])[0])
                return self._send(200, {"lines": W.log_lines(a.sup, job, min(n, 2000))})
        except Exception as e:                           # noqa: BLE001
            return self._send(500, {"error": str(e)})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            b = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, OSError):
            return self._send(400, {"msg": "bad request"})
        if not u.path.startswith("/agent/"):
            return self._send(404, {"msg": "not found"})
        try:
            self._send(200, self.agent.post(u.path[len("/agent/"):], b))
        except Exception as e:                           # noqa: BLE001
            self._send(500, {"msg": "error: %s" % e})


def main():
    ap = argparse.ArgumentParser(description="Modem box agent (Pi): runs the modems, serves them to the mini PC.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--port", type=int, default=8010, help="port (default 8010)")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--field", default=None, help="the ~/field folder (default: the real user's)")
    ap.add_argument("--start", action="store_true",
                    help="start the modems that have a role straight away (default: they stay off until you press "
                         "Start / switch one on on the mini PC's Modems page)")
    ap.add_argument("--no-start", action="store_true", help=argparse.SUPPRESS)   # the old flag: now the default
    args = ap.parse_args()
    field = os.path.expanduser(args.field) if args.field else C.field_dir()
    os.makedirs(field, exist_ok=True)
    agent = Agent(field)
    for pid, cmd in kill_leftovers():
        C.warn("stopped a modem tool left running earlier: pid %d  %s" % (pid, cmd))
    W._track_wanted(agent.sup)

    def watchdog():
        while True:
            time.sleep(5)
            try:
                W.watchdog_tick(agent.sup)
            except Exception as e:                       # noqa: BLE001
                W._auto_note("watchdog error: %s" % e)
            try:
                W.heal_tick(agent.sup, pc=False)
            except Exception as e:                       # noqa: BLE001
                W._auto_note("self-heal error: %s" % e)
    threading.Thread(target=watchdog, daemon=True).start()
    if args.start and not args.no_start:
        for slot in W.SLOTS:
            cmd, err = W.slot_cmd(slot)
            if cmd:
                C.info("%s: %s" % (slot, agent.sup.start("m_" + slot)))
            else:
                C.info("%s: not started (%s)" % (slot, err))
    else:
        C.info("modems stay off until you start them from the mini PC's Modems page")
    Handler.agent = agent
    srv = ThreadingHTTPServer((args.bind, args.port), Handler)

    def on_term(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGHUP, on_term)
    C.info("modem agent on port %d (%s) - the mini PC's dashboard pulls from here. Ctrl-C to stop."
           % (args.port, socket.gethostname()))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        C.info("stopping the modems...")
        agent.sup.stop_all()
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Rig watch: run on the MINI PC during a test. Every few seconds it checks the link to the modem box (Pi), each
modem, the dashboard's jobs, the Pi's clock and this PC's network addresses, and prints a line ONLY when something
changes (link lost / back and for how long, a modem stopped / restarted / gone from the USB, a job started /
stopped, an address appeared / went). A status line every minute. Ctrl-C prints a summary.

  python3 tools/rig_watch.py                    # Pi at 10.1.0.52 (falls back to fbs-pi.local), dashboard on :8000
  python3 tools/rig_watch.py --pi 192.168.2.4

Everything also goes to ~/field/rig_watch.log. Keep it running even if your SSH drops:
  nohup python3 tools/rig_watch.py > /dev/null 2>&1 &      then      tail -f ~/field/rig_watch.log
"""
import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

LOG = None
EVENTS = {"link_down": 0, "link_down_s": 0.0, "longest_down_s": 0.0, "modem_restart": 0, "modem_stop": 0,
          "modem_gone": 0, "job_stop": 0, "addr_change": 0, "clock_warn": 0, "dash_down": 0}


def say(msg):
    line = "%s  %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    if LOG:
        LOG.write(line + "\n")
        LOG.flush()


def get(url, t=3.0):
    with urllib.request.urlopen(url, timeout=t) as r:
        return json.loads(r.read().decode())


def ping(host):
    try:
        return subprocess.run(["ping", "-c", "1", "-W", "1", host], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def addrs():
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True).stdout
    except OSError:
        return set()
    return {"%s %s" % (l.split()[1], l.split()[3]) for l in out.splitlines() if len(l.split()) > 3
            and l.split()[1] != "lo"}


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--pi", default="10.1.0.52")
    ap.add_argument("--dash", default="http://127.0.0.1:8000")
    ap.add_argument("--every", type=float, default=3.0)
    args = ap.parse_args()
    field = os.path.join(os.path.expanduser("~" + (os.environ.get("SUDO_USER") or "")), "field")
    os.makedirs(field, exist_ok=True)
    LOG = open(os.path.join(field, "rig_watch.log"), "a")
    say("=== rig watch started (Pi %s, dashboard %s)" % (args.pi, args.dash))

    hosts = [args.pi, "fbs-pi.local"]
    pi_ok, down_since, last_host = None, None, None
    slots = {}                       # slot -> (running, present, uptime)
    jobs = None
    dash_ok = None
    net = addrs()
    say("this PC: " + (" | ".join(sorted(net)) or "no addresses"))
    t_status, t0 = 0, time.time()
    try:
        while True:
            now = time.time()
            # ---------------------------------------------------------------- the Pi
            st, host = None, None
            for h in ([last_host] if last_host else []) + [h for h in hosts if h != last_host]:
                try:
                    st = get("http://%s:8010/agent/status" % h)
                    host = h
                    break
                except Exception:                           # noqa: BLE001
                    continue
            ok = st is not None
            if ok != pi_ok:
                if not ok:
                    down_since = now
                    say("!! LINK TO THE PI LOST (agent not answering; ping %s: %s)" % (
                        args.pi, "answers - so the network is up, the agent is not" if ping(args.pi)
                        else "no answer - the network to the Pi is down"))
                    EVENTS["link_down"] += 1
                elif pi_ok is False:
                    gap = now - down_since
                    EVENTS["link_down_s"] += gap
                    EVENTS["longest_down_s"] = max(EVENTS["longest_down_s"], gap)
                    say("   link to the Pi back after %.0f s (via %s)" % (gap, host))
                else:
                    say("   Pi agent answers at %s (%s)" % (host, st.get("host")))
                pi_ok = ok
            if host and host != last_host and last_host:
                say("   Pi now answers at %s (was %s)" % (host, last_host))
            last_host = host or last_host
            if st:
                off = st.get("time", now) - now
                if abs(off) > 3:
                    EVENTS["clock_warn"] += 1
                    if EVENTS["clock_warn"] in (1, 20, 200):
                        say("!! the Pi's clock is %+.0f s from this PC's (time sync not working?)" % off)
                for m in (st.get("modems") or {}).get("slots", []):
                    s = m.get("slot")
                    cur = (bool(m.get("running")), bool(m.get("present")), m.get("uptime") or 0)
                    old = slots.get(s)
                    name = m.get("label") or s
                    if old is not None:
                        if old[1] and not cur[1]:
                            EVENTS["modem_gone"] += 1
                            say("!! %s is GONE from the USB on the Pi" % name)
                        elif cur[1] and not old[1]:
                            say("   %s is back on the USB" % name)
                        if old[0] and not cur[0]:
                            EVENTS["modem_stop"] += 1
                            say("!! %s stopped (%s)" % (name, (m.get("last") or "")[:120]))
                        elif cur[0] and not old[0]:
                            say("   %s running (%s)" % (name, m.get("role") or "-"))
                        elif cur[0] and old[0] and cur[2] + 10 < old[2]:
                            EVENTS["modem_restart"] += 1
                            say("!! %s restarted by itself (was up %.0f s) - last: %s" % (
                                name, old[2], (m.get("last") or "")[:120]))
                    else:
                        say("   %s: %s, %s, role %s" % (name, "running" if cur[0] else "stopped",
                                                         "on USB" if cur[1] else "NOT on USB", m.get("role") or "-"))
                    slots[s] = cur
            # ---------------------------------------------------------------- the dashboard
            try:
                live = get(args.dash + "/api/v2/live")
            except Exception:                               # noqa: BLE001
                live = None
            if (live is not None) != dash_ok:
                if live is None:
                    EVENTS["dash_down"] += 1
                    say("!! dashboard not answering at %s" % args.dash)
                elif dash_ok is False:
                    say("   dashboard answers again")
                dash_ok = live is not None
            if live:
                cur = {k for k, v in (live.get("jobs") or {}).items() if v.get("running") and not v.get("remote")}
                if jobs is not None:
                    for k in sorted(cur - jobs):
                        say("   job started: %s" % k)
                    for k in sorted(jobs - cur):
                        EVENTS["job_stop"] += 1
                        say("   job stopped: %s" % k)
                else:
                    say("   jobs running on this PC: %s" % (", ".join(sorted(cur)) or "none"))
                jobs = cur
            # ---------------------------------------------------------------- this PC's network
            n = addrs()
            if n != net:
                EVENTS["addr_change"] += 1
                for a in sorted(n - net):
                    say("   address added on this PC: %s" % a)
                for a in sorted(net - n):
                    say("!! address gone on this PC: %s (an SSH session to it would drop)" % a)
                net = n
            # ---------------------------------------------------------------- once a minute
            if now - t_status > 60:
                t_status = now
                ms = ", ".join("%s %s" % (k, "up %.0fm" % (v[2] / 60) if v[0] else "STOPPED")
                               for k, v in sorted(slots.items()))
                say("-- %s | Pi %s | modems: %s | jobs: %s | dropouts so far %d" % (
                    time.strftime("%H:%M"), "ok" if pi_ok else "DOWN", ms or "?",
                    ", ".join(sorted(jobs or [])) or "none", EVENTS["link_down"]))
            time.sleep(max(0.5, args.every - (time.time() - now)))
    except KeyboardInterrupt:
        pass
    mins = (time.time() - t0) / 60
    say("=== summary over %.0f min: link to Pi lost %d x (%.0f s in total, longest %.0f s), modems stopped %d x, "
        "restarted by themselves %d x, gone from USB %d x, dashboard down %d x, jobs stopped %d x, address "
        "changes %d" % (mins, EVENTS["link_down"], EVENTS["link_down_s"], EVENTS["longest_down_s"],
                        EVENTS["modem_stop"], EVENTS["modem_restart"], EVENTS["modem_gone"], EVENTS["dash_down"],
                        EVENTS["job_stop"], EVENTS["addr_change"]))


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Modem doctor: finds out WHY the modems keep dropping / hanging. Run it on the box the modems plug into (the Pi):

  sudo python3 modems/doctor.py            # check only, changes nothing
  sudo python3 modems/doctor.py --fix      # also apply the safe fixes (then reboot if it says so)

Checks: power (Pi under-voltage, USB current), USB drops in the kernel log, each modem's USB position and speed,
ModemManager / brltty grabbing the ports, USB autosuspend, who holds each port, whether each FREE port answers AT,
the Modems page USB bindings, and the modem agent + its logs. Ends with a short list of what is wrong.
"""
import glob
import json
import os
import re
import select
import subprocess
import sys
import termios
import time

VENDORS = {"1d12": "Calyx", "2c7c": "Quectel"}
PROBLEMS, FIXED, REBOOT = [], [], []
FIX = "--fix" in sys.argv


def sh(cmd, t=10):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=t).stdout
    except Exception as e:
        return "(%s)" % e


def head(t):
    print("\n== " + t)


def bad(msg):
    PROBLEMS.append(msg)
    print("   !! " + msg)


def rd(p):
    try:
        return open(p).read().strip()
    except OSError:
        return ""


def home():
    u = os.environ.get("SUDO_USER")
    if u:
        try:
            import pwd
            return pwd.getpwnam(u).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


def devices():
    out = []
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        base = os.path.basename(d)
        v = rd(os.path.join(d, "idVendor")).lower()
        if ":" in base or v not in VENDORS:
            continue
        ttys = sorted({os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "ttyUSB*"))} |
                      {os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "tty", "ttyACM*"))},
                      key=lambda p: (len(p), p))
        out.append({"usb": base, "kind": VENDORS[v], "vendor": v, "product": rd(os.path.join(d, "product")),
                    "speed": rd(os.path.join(d, "speed")), "power": rd(os.path.join(d, "power/control")),
                    "ttys": ttys, "path": d})
    return out


def at(port, cmd="AT", wait=2.0):
    fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        a = termios.tcgetattr(fd)
        a[0] = a[1] = a[3] = 0
        a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        a[4] = a[5] = termios.B115200
        termios.tcsetattr(fd, termios.TCSANOW, a)
        termios.tcflush(fd, termios.TCIOFLUSH)
        os.write(fd, (cmd + "\r").encode())
        buf, t0 = b"", time.time()
        while time.time() - t0 < wait:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    c = os.read(fd, 4096)
                except BlockingIOError:
                    continue
                if not c:
                    return "(port hung up)"
                buf += c
                if re.search(rb"\r\n(OK|ERROR)\r\n", buf):
                    break
        return buf.decode(errors="replace").strip() or "(no answer)"
    finally:
        os.close(fd)


def main():
    if os.geteuid() != 0:
        sys.exit("run with sudo:  sudo python3 modems/doctor.py")
    print("modem doctor - %s - %s" % (os.uname().nodename, time.strftime("%Y-%m-%d %H:%M:%S")))
    is_pi = "Raspberry Pi" in rd("/proc/device-tree/model")

    # ------------------------------------------------------------------ power
    head("1. power")
    if is_pi:
        thr = sh("vcgencmd get_throttled").strip()
        print("   " + (thr or "vcgencmd not found"))
        m = re.search(r"0x([0-9a-fA-F]+)", thr)
        if m:
            v = int(m.group(1), 16)
            if v & 0x1:
                bad("UNDER-VOLTAGE right now - the power supply is too weak (use the official 27 W 5 V/5 A supply)")
            elif v & 0x10000:
                bad("under-voltage has happened since boot - the supply dips when the modems draw current")
        print("   " + sh("vcgencmd pmic_read_adc EXT5V_V").strip())
        cfg = "/boot/firmware/config.txt" if os.path.exists("/boot/firmware/config.txt") else "/boot/config.txt"
        if re.search(r"^usb_max_current_enable=1", rd(cfg), re.M):
            print("   usb_max_current_enable=1 is set")
        else:
            bad("the Pi limits its USB ports to 600 mA in total (usb_max_current_enable not set) - 3 modems need more")
            if FIX:
                with open(cfg, "a") as fh:
                    fh.write("\nusb_max_current_enable=1\n")
                FIXED.append("set usb_max_current_enable=1 in %s" % cfg)
                REBOOT.append("USB current")
    else:
        print("   not a Pi - skipping the Pi power checks")

    # ------------------------------------------------------------------ USB devices
    head("2. modems on the USB")
    devs = devices()
    if not devs:
        bad("no Calyx or Quectel on the USB at all - check cables / hub power (lsusb)")
    for d in devs:
        sp = d["speed"]
        print("   %-7s at USB %-8s %-22s speed %s Mbps  ports %s  power %s" % (
            d["kind"], d["usb"], d["product"][:22], sp or "?", " ".join(d["ttys"]) or "NONE", d["power"]))
        if sp and sp.isdigit() and int(sp) < 480:
            bad("%s at %s runs at %s Mbps (USB 1 speed) - bad cable / hub, try another cable or port"
                % (d["kind"], d["usb"], sp))
        if not d["ttys"] and not glob.glob(os.path.join(d["path"], d["usb"] + ":*")):
            bad("%s at %s is on the USB but the Pi cannot even set it up (no interfaces - kernel says \"can't set "
                "config, error -71\"): a USB cable / socket / power fault. Move it to another socket and cable"
                % (d["kind"], d["usb"]))
        elif not d["ttys"]:
            bad("%s at %s has no serial ports - the driver is not bound%s" % (
                d["kind"], d["usb"], " (needs: modprobe option + new_id 1d12 0101)" if d["vendor"] == "1d12" else ""))
            if FIX and d["vendor"] == "1d12":
                sh("modprobe option")
                try:
                    open("/sys/bus/usb-serial/drivers/option1/new_id", "w").write("1d12 0101\n")
                except OSError:
                    pass
                FIXED.append("loaded the Calyx serial driver")
        if d["power"] == "auto":
            bad("USB autosuspend is ON for the %s at %s - it can put the modem to sleep" % (d["kind"], d["usb"]))
    calyx = [d for d in devs if d["vendor"] == "1d12"]
    print("   %d Calyx, %d Quectel" % (len(calyx), len(devs) - len(calyx)))
    print(sh("lsusb -t").rstrip().replace("\n", "\n   ").join(["   ", ""]))

    # ------------------------------------------------------------------ kernel log
    head("3. USB drops in the kernel log (since boot)")
    klog = sh("journalctl -k -b --no-pager -o short-monotonic 2>/dev/null || dmesg", 20)
    pats = {"disconnect": r"USB disconnect", "error -71 (power / cable)": r"error -71|-EPROTO",
            "over-current": r"over-current|overcurrent", "under-voltage": r"[Uu]ndervoltage|under-voltage",
            "reset": r"reset (high|full|super)-speed", "port converter gone": r"converter now disconnected",
            "cannot enumerate": r"unable to enumerate|device descriptor read"}
    up = float(rd("/proc/uptime").split()[0] or 0)
    print("   up for %.0f min" % (up / 60))
    for name, p in pats.items():
        print("   %-26s %d" % (name, len(re.findall(p, klog))))
    drops = {}                                       # usb position -> [seconds since boot of each disconnect]
    for m in re.finditer(r"\[\s*([\d.]+)\][^\n]*usb ([\d-]+[\d.]*): USB disconnect", klog):
        drops.setdefault(m.group(2), []).append(float(m.group(1)))
    kinds = {d["usb"]: d["kind"] for d in devs}
    for usb, ts in sorted(drops.items()):
        late = [t for t in ts if t > 60]             # the first minute after boot is the modems starting up
        print("   USB %-6s (%s) dropped off %d x, last %.0f min ago" % (
            usb, kinds.get(usb, "gone now"), len(ts), (up - ts[-1]) / 60))
        if late:
            bad("%s at USB %s dropped off the USB %d x since boot (last %.0f min ago)%s" % (
                kinds.get(usb, "a device"), usb, len(late), (up - late[-1]) / 60,
                " and could not come back at first (error -71: power or cable)" if re.search(
                    r"usb %s:[^\n]*error -71" % re.escape(usb), klog) else ""))
    q = [l for l in klog.splitlines() if re.search(r"2c7c|Quectel|RG255", l, re.I)]
    if not any(d["vendor"] == "2c7c" for d in devs):
        bad("the Quectel (5G) is NOT on the USB at all%s - check its power and cable (it needs the most current of the three)" % (
            " (it was seen earlier this boot, then dropped)" if q else " (never seen this boot)"))
    print("   Quectel in the kernel log: %d lines" % len(q))
    for l in q[-5:]:
        print("   | " + l[:150])
    lines = [l for l in klog.splitlines() if re.search("|".join(pats.values()), l)]
    for l in lines[-12:]:
        print("   | " + l[:150])

    # ------------------------------------------------------------------ things that grab the ports
    head("4. other programs on the modem ports")
    mm = sh("systemctl is-active ModemManager").strip()
    rule = os.path.exists("/etc/udev/rules.d/77-fbs-modem-ignore.rules")
    print("   ModemManager: %s, ignore rule: %s" % (mm or "?", "yes" if rule else "NO"))
    if mm == "active" and not rule:
        bad("ModemManager is running and NOT told to leave the modems alone - it sends its own AT commands")
        if FIX:
            repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            sh("sh %s/setup/modem_ignore.sh" % repo, 30)
            FIXED.append("ModemManager told to ignore the modems")
    if sh("systemctl is-active brltty").strip() == "active" or sh("pgrep -x brltty").strip():
        bad("brltty (braille driver) is running - it grabs USB serial ports")
        if FIX:
            sh("systemctl stop brltty brltty-udev; systemctl mask brltty brltty-udev", 30)
            FIXED.append("brltty stopped and masked")
    auto = rd("/sys/module/usbcore/parameters/autosuspend")
    print("   USB autosuspend default: %s s" % auto)
    if any(d["power"] == "auto" for d in devs) and FIX:
        with open("/etc/udev/rules.d/78-fbs-modem-awake.rules", "w") as fh:
            fh.write('# FBS rig: never put the modems to sleep\n'
                     'ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="1d12", ATTR{power/control}="on"\n'
                     'ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="2c7c", ATTR{power/control}="on"\n')
        for d in devs:
            try:
                open(os.path.join(d["path"], "power/control"), "w").write("on")
            except OSError:
                pass
        sh("udevadm control --reload")
        FIXED.append("USB autosuspend turned off for the modems (now and after reboots)")

    # ------------------------------------------------------------------ ports
    head("5. each port: who has it open, does it answer")
    for d in devs:
        for t in d["ttys"]:
            port = "/dev/" + t
            users = sh("fuser %s 2>/dev/null" % port).split()
            names = sorted({sh("ps -o args= -p %s" % u).strip()[:70] for u in users})
            if users:
                print("   %-14s %-7s in use by: %s" % (port, d["kind"], "; ".join(names)))
                continue
            locked = os.path.exists("/tmp/fbs_modem_%s.lock" % d["usb"]) and \
                sh("fuser /tmp/fbs_modem_%s.lock 2>/dev/null" % d["usb"]).strip()
            if locked:
                print("   %-14s %-7s free, but a scan holds this modem - not touching it" % (port, d["kind"]))
                continue
            try:
                ans = at(port).replace("\r", " ").replace("\n", " ")
            except OSError as e:
                ans = "(cannot open: %s)" % e
            print("   %-14s %-7s AT -> %s" % (port, d["kind"], ans[:60]))
    for d in calyx:
        if all(sh("fuser /dev/%s 2>/dev/null" % t).strip() == "" for t in d["ttys"]) and d["ttys"]:
            try:
                ok = [t for t in d["ttys"] if "OK" in at("/dev/" + t)]
            except OSError:
                ok = []
            if not ok:
                bad("the Calyx at %s does not answer AT on any port - it is hung: unplug it for 10 s" % d["usb"])

    # ------------------------------------------------------------------ settings vs reality
    head("6. Modems page settings (USB bindings)")
    sp = os.path.join(home(), "field", "dash_settings.json")
    try:
        mods = json.load(open(sp)).get("modems", {})
    except (OSError, ValueError):
        mods = {}
        print("   no settings file at %s (defaults)" % sp)
    here = {d["usb"] for d in calyx}
    for slot in ("calyx1", "calyx2", "quectel"):
        c = mods.get(slot) or {}
        print("   %-8s role %-6s bound to USB %s" % (slot, c.get("role", "-"), c.get("usb") or "(auto)"))
        if slot != "quectel" and c.get("usb") and c["usb"] not in here:
            bad("%s is bound to USB %s but no Calyx is there now (plugged into another socket?) - "
                "clear its binding (the fixed dashboard now falls back by itself)" % (slot, c["usb"]))

    # ------------------------------------------------------------------ agent + logs
    head("7. the modem agent and what the modems said last")
    print("   fbs-pi-agent: %s" % (sh("systemctl is-active fbs-pi-agent").strip() or "?"))
    for l in sh("journalctl -u fbs-pi-agent -n 8 --no-pager", 15).splitlines()[-8:]:
        print("   | " + l[:150])
    logdir = os.path.join(home(), "field", "dashboard_logs")
    for f in sorted(glob.glob(os.path.join(logdir, "m_*.log"))):
        txt = open(f, errors="replace").read()[-200000:]
        n_hang = len(re.findall(r"did not finish the scan", txt))
        n_gone = len(re.findall(r"port closed|waiting for the modem to come back", txt))
        n_none = len(re.findall(r"No modem AT port found", txt))
        n_back = len(re.findall(r"did not come back", txt))
        print("   %s: hung scans %d, port dropped %d, not found %d, never came back %d"
              % (os.path.basename(f), n_hang, n_gone, n_none, n_back))
        for l in [l for l in txt.splitlines() if l.strip()][-4:]:
            print("   | " + l[:150])
        if n_gone > 3 or n_back:
            bad("%s: the modem's port keeps dropping - power / cable (see 1 and 3)" % os.path.basename(f))
        if n_none > 3:
            bad("%s: the scan often cannot find its modem (binding, driver or another scan has it)"
                % os.path.basename(f))

    # ------------------------------------------------------------------ network to the mini PC
    head("8. network (the Calyx are also USB network cards: usb0 / usb1)")
    print("   " + " | ".join(l.strip() for l in sh("ip -4 -o addr show | awk '{print $2, $4}'").splitlines()))
    routes = sh("ip route show default").strip().splitlines()
    for r in routes:
        print("   default route: " + r)
    modem_if = []
    for n in sorted(glob.glob("/sys/class/net/*")):
        v = ""
        d = os.path.realpath(os.path.join(n, "device"))
        for _ in range(6):
            v = rd(os.path.join(d, "idVendor")).lower()
            if v:
                break
            d = os.path.dirname(d)
        if v in VENDORS:
            modem_if.append(os.path.basename(n))
    nm = sh("nmcli -t -f DEVICE,STATE dev 2>/dev/null")
    managed = [i for i in modem_if if re.search(r"^%s:(connected|connecting)" % re.escape(i), nm, re.M)]
    print("   modem network cards: %s (NetworkManager using: %s)" % (" ".join(modem_if) or "none",
                                                                    " ".join(managed) or "none"))
    if managed:
        bad("NetworkManager runs the modems' own network cards (%s) - every time a modem resets it re-does the "
            "Pi's network and routes, which can drop SSH and the link to the mini PC" % " ".join(managed))
    if any(re.search(r"dev (%s)\b" % "|".join(map(re.escape, modem_if)), r) for r in routes) and modem_if:
        bad("a default route goes out through a modem's network card - traffic meant for the mini PC / your "
            "laptop can leave the wrong way")
    if managed and FIX:
        with open("/etc/udev/rules.d/79-fbs-modem-nonet.rules", "w") as fh:
            fh.write("# FBS rig: the modems are used over AT only - keep NetworkManager off their USB network cards\n"
                     'SUBSYSTEM=="net", ACTION=="add", ATTRS{idVendor}=="1d12", ENV{NM_UNMANAGED}="1"\n'
                     'SUBSYSTEM=="net", ACTION=="add", ATTRS{idVendor}=="2c7c", ENV{NM_UNMANAGED}="1"\n')
        sh("udevadm control --reload")
        for i in managed:
            sh("nmcli dev disconnect %s; nmcli dev set %s managed no" % (i, i), 20)
        FIXED.append("NetworkManager no longer runs the modems' network cards (%s)" % " ".join(managed))

    # ------------------------------------------------------------------ summary
    head("SUMMARY")
    if not PROBLEMS:
        print("   nothing wrong found")
    for p in PROBLEMS:
        print("   - " + p)
    for f in FIXED:
        print("   fixed: " + f)
    if REBOOT:
        print("   REBOOT the Pi to finish: sudo reboot")
    if PROBLEMS and not FIX:
        print("   run again with --fix to apply the safe fixes")


if __name__ == "__main__":
    main()

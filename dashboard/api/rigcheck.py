"""Rig check: one look at everything the rig needs, each line green / amber / red with what to do about it.

Cheap and safe: it reads sysfs, files and the dashboard's own state, and never opens a radio or a modem port.
The one exception is the "Probe blades" button (probe=True), which runs `bladeRF-cli ... version` on each blade
that no running tool is using.

    check(sup)              -> {"t", "groups": [{"name", "items": [item...]}], "count": {"ok","info","warn","bad"}}
    check(sup, probe=True)  -> the same, with each free blade opened once
    summary()               -> the counts from the last check (for the menu badge), or None
    item = {"name", "status": "ok"|"info"|"warn"|"bad", "text", "fix"}
"""
import ctypes.util
import importlib.util
import os
import shutil
import subprocess
import time
from pathlib import Path

import core.common as C
from dashboard.api.base import field, settings
from dashboard.api.hardware import blades, calyx_devices, quectel_devices, uses_blade
from dashboard.api.lists import decode_status
from dashboard.api.modems import modems_state
from dashboard.api.pi import pi_on, pi_state
from dashboard.api.system import MON

LAST = {"t": 0.0, "v": None}
_SLOW = {"t": 0.0, "v": None}          # software checks: they do not change while the rig runs
_PROBE = {"t": 0.0, "v": {}}           # serial -> item from the last "Probe blades"
STOPPED_BY_US = (None, 0, -2, -9, -15, 130, 137, 143)

# which file each modem slot writes, to see if it is still finding cells
SLOT_FILE = {"calyx1": "modem_cells.csv", "calyx2": "modem_cells.csv", "quectel": "modem5g_cells.csv"}


def _item(name, status, text, fix=""):
    return {"name": name, "status": status, "text": text, "fix": fix}


def _run(cmd, timeout=3):
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=timeout)
        return r.returncode, r.stdout.strip()
    except (OSError, subprocess.SubprocessError) as e:
        return None, str(e)


def _age(path):
    try:
        return time.time() - os.path.getmtime(path)
    except OSError:
        return None


def _mins(s):
    return "%d s" % s if s < 120 else "%d min" % (s // 60) if s < 7200 else "%.1f h" % (s / 3600)


# --------------------------------------------------------------------------------------------- mini PC
def mini_pc(sup):
    out = []
    if os.geteuid() == 0:
        out.append(_item("Run as root", "ok", "the dashboard runs with sudo (the radios need it)"))
    else:
        out.append(_item("Run as root", "warn", "the dashboard is not running as root - blade tools may fail",
                         "sudo sh setup/dashboard_service.sh  (or start it with sudo)"))
    f = field()
    try:
        os.makedirs(f, exist_ok=True)
        probe = os.path.join(f, ".rigcheck")
        with open(probe, "w") as fh:
            fh.write("ok")
        os.remove(probe)
        du = shutil.disk_usage(f)
        gb = du.free / 1e9
        st = "bad" if gb < 2 else "warn" if gb < 10 else "ok"
        out.append(_item("Results folder", st, "%s - %.0f GB free" % (f, gb),
                         "" if st == "ok" else "delete old recordings on the Files / logs page"))
    except OSError as e:
        out.append(_item("Results folder", "bad", "cannot write to %s: %s" % (f, e), "check the folder's owner"))
    snap = MON.snapshot()
    t = snap.get("cpu_temp")
    if t is not None:
        st = "bad" if t >= 90 else "warn" if t >= 80 else "ok"
        out.append(_item("CPU temperature", st, "%.0f °C" % t,
                         "" if st == "ok" else "CPU boost off on the System page (cools it most), fan full speed, "
                                               "keep its vents clear"))
    fl = snap.get("fans") or []
    if fl:
        rpms = [f["rpm"] for f in fl if f.get("rpm") is not None]
        if rpms and not any(rpms) and t is not None and t >= 70:
            out.append(_item("Fan", "bad", "not spinning at %.0f °C" % t, "check the fan; set the BIOS fan mode to "
                                                                          "Performance / Full"))
        else:
            out.append(_item("Fan", "ok", ", ".join("%s rpm" % r for r in rpms) or "found (no speed sensor)"))
    else:
        out.append(_item("Fan", "info", "not visible to Linux - the BIOS runs it",
                         "if it runs hot: BIOS fan mode Performance / Full (Del or F2 at boot)"))
    hist = [h for h in MON.history()[-15:] if h.get("per")]
    if len(hist) >= 5:
        busy = sum(1 for h in hist if max(h["per"]) >= 90)
        tot = sum(h["cpu"] or 0 for h in hist) / len(hist)
        if busy >= 0.7 * len(hist) and tot < 50:
            top = (MON.top(1, "cpu") or [{}])[0]
            out.append(_item("CPU load", "info", "one core flat out while the total is only %.0f%% - busiest: %s "
                             "(%.0f%% = one core)" % (tot, (top.get("cmd") or "?")[:60], top.get("cpu") or 0),
                             "normal: that tool does its heavy work in one thread, so it runs one core at full boost - "
                             "that is why the temperature is high at low total CPU. CPU boost off cools it most"))
        else:
            out.append(_item("CPU load", "ok", "%.0f%% total, spread over the cores" % tot))

    mem = snap.get("mem") or {}
    if mem.get("total_mb"):
        pc = 100.0 * mem.get("used_mb", 0) / mem["total_mb"]
        out.append(_item("Memory", "warn" if pc > 90 else "ok", "%.0f%% used" % pc,
                         "stop tools you are not using" if pc > 90 else ""))
    rc, txt = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if rc == 0 and txt in ("yes", "no"):
        out.append(_item("Clock", "ok" if txt == "yes" else "info",
                         "synced" if txt == "yes" else "not synced to a time server (normal in the field)",
                         "" if txt == "yes" else "fine on its own; matters only when comparing times with other kit"))
    return out


# --------------------------------------------------------------------------------------------- blades
def _blade_users(sup):
    return [n for n in list(sup.procs) if sup.running(n) and (uses_blade(n) or n in ("array", "array_check"))]


def probe_blades(sup):
    """Open each blade nobody is using with bladeRF-cli once (firmware + FPGA answer = the blade works)."""
    busy = _blade_users(sup)
    res = {}
    cli = shutil.which("bladeRF-cli")
    for b in C.list_blades():
        s = b["serial"]
        name = "Blade %s… open test" % s[:8]
        if not cli:
            res[s] = _item(name, "warn", "bladeRF-cli is not installed", "run setup/ubuntu.sh")
        elif busy:
            res[s] = _item(name, "info", "skipped - in use by %s" % ", ".join(busy), "stop those tools to test it")
        else:
            rc, txt = _run([cli, "-d", "*:serial=%s" % s, "-e", "version"], timeout=25)
            fw = [ln.split(":", 1)[1].strip() for ln in txt.splitlines() if "Firmware version" in ln]
            fpga = [ln.split(":", 1)[1].strip() for ln in txt.splitlines() if "FPGA version" in ln]
            if rc == 0 and fpga and "unknown" not in fpga[0].lower():
                try:
                    rb = _readback(s)
                except Exception as e:                   # noqa: BLE001
                    rb = "clock read-back failed: %s" % e
                res[s] = _item(name, "ok", "opens OK - firmware %s, FPGA %s%s" % ((fw or ["?"])[0], fpga[0],
                                                                               "; " + rb if rb else ""))
            elif rc == 0:
                res[s] = _item(name, "warn", "opens, but no FPGA loaded (%s)" % (fpga or ["?"])[0],
                               "check the FPGA image is installed (setup/ubuntu.sh)")
            else:
                last = (txt.splitlines() or ["no answer"])[-1][:160]
                res[s] = _item(name, "bad", "did not open: %s" % last, "unplug it, plug it back in, test again")
    _PROBE.update(t=time.time(), v=res)


def _usb_controller(usb):
    """The PCI address of the USB host controller a device hangs off (USB 2 and 3 ports of one controller share it)."""
    try:
        p = "/sys/bus/usb/devices/usb%s" % usb.split("-")[0]
        if not os.path.exists(p):
            return None
        return os.path.basename(os.path.dirname(os.path.realpath(p))) or None
    except (OSError, IndexError):
        return None


def _readback(serial):
    """Open a blade and read its clock source, clock out and RF chip temperature -> text."""
    import ctypes as ct
    from df.radio.bladerf import Blade, Lib
    b = Blade(Lib(), serial, "probe")
    got = []
    try:
        lib, dev = b.L.lib, b.dev
        for fn, typ, show in (("bladerf_get_clock_select", ct.c_int,
                               lambda v: "clock: %s" % ("EXTERNAL (from CLK IN)" if v == 1 else "own (onboard)")),
                              ("bladerf_get_clock_output", ct.c_bool,
                               lambda v: "clock out: %s" % ("ON" if v else "off")),
                              ("bladerf_get_rfic_temperature", ct.c_float, lambda v: "RF chip %.0f °C" % v)):
            try:
                f = getattr(lib, fn)
                f.argtypes = [ct.c_void_p, ct.POINTER(typ)]
                v = typ()
                if f(dev, ct.byref(v)) == 0:
                    got.append(show(v.value))
            except Exception:                            # noqa: BLE001 - an older library lacks some calls
                continue
    finally:
        b.close()
    return ", ".join(got)


def blade_items(sup):
    out = []
    bl = blades()
    roles = settings()["blades"]
    if not bl:
        out.append(_item("BladeRF", "bad", "no BladeRF on the USB", "plug it into a blue (USB 3) port"))
    else:
        n = len(bl)
        out.append(_item("BladeRF count", "ok" if n != 2 else "info",
                         "%d plugged in%s" % (n, "" if n >= 3 else " - the 4-antenna array needs 3")))
    for b in bl:
        sp = b.get("speed_mbps")
        role = {"decode": "decode", "df": "DF"}.get(b.get("role"), b.get("role") or "no role set")
        name = "Blade %s… (%s)" % (b["serial"][:8], role)
        ctl = _usb_controller(b["usb"])
        b["ctl"] = ctl
        if sp and sp >= 5000:
            out.append(_item(name, "ok", "USB 3 (%d Mb/s) on port %s, USB controller %s" % (sp, b["usb"], ctl or "?")))
        else:
            out.append(_item(name, "warn", "only USB 2 (%s Mb/s) on port %s - too slow for wide captures" %
                             (sp or "?", b["usb"]), "use a blue USB 3 port and a USB 3 cable, no hub"))
        if b["serial"] in _PROBE["v"]:
            out.append(_PROBE["v"][b["serial"]])
    by_ctl = {}
    for b in bl:
        if b.get("ctl"):
            by_ctl.setdefault(b["ctl"], []).append(b["serial"][:8])
    for ctl, ser in by_ctl.items():
        if len(ser) >= 2:
            out.append(_item("USB sharing", "warn", "blades %s share one USB controller (%s) - they split its bandwidth"
                             % (" + ".join(ser), ctl), "move one blade to a port on another controller (often the "
                             "other side or the back of the PC), then Check again"))
    try:
        from dashboard.stats import blade_temp
        bt = blade_temp(probe=False)
    except Exception:                                    # noqa: BLE001
        bt = None
    if bt is not None:
        out.append(_item("Blade temperature", "warn" if bt >= 80 else "ok", "%.0f °C" % bt,
                         "give the blade air / a heatsink; phase drifts as it heats" if bt >= 80 else ""))
    present = {b["serial"] for b in bl}
    for serial, role in roles.items():
        if role and serial not in present:
            out.append(_item("Blade %s… (%s)" % (serial[:8], role), "warn", "set in Settings but not plugged in",
                             "plug it in, or change the blade roles in Settings"))
    try:
        ok = bool(os.path.exists("/usr/local/lib/libbladeRF.so") or ctypes.util.find_library("bladeRF"))
    except Exception:                                    # noqa: BLE001
        ok = False
    out.append(_item("libbladeRF", "ok" if ok else "bad", "installed" if ok else "not found",
                     "" if ok else "run setup/ubuntu.sh"))
    busy = _blade_users(sup)
    if busy:
        out.append(_item("In use by", "info", ", ".join(busy)))
    return out


# --------------------------------------------------------------------------------------------- modems + Pi
def pi_items():
    if not pi_on():
        return [_item("Modem box (Pi)", "info", "not used - the modems are run by this PC",
                      "turn it on in Settings if the modems are on the Pi")]
    ps = pi_state()
    out = []
    if ps["ok"]:
        out.append(_item("Modem box (Pi)", "ok", "%s answers in %s ms" % (ps.get("pi_host") or ps.get("addr"),
                                                                           ps.get("rtt_ms"))))
    else:
        out.append(_item("Modem box (Pi)", "bad", "no answer (%s)" % (ps.get("err") or "not found yet"),
                         "is the Pi on and its cable in? then: sudo systemctl restart fbs-pi-agent (on the Pi)"))
        return out
    off = ps.get("offset_s")
    if off is not None:
        st = "warn" if abs(off) > 2 else "ok"
        out.append(_item("Pi clock", st, "%+.1f s from this PC" % off,
                         "" if st == "ok" else "run setup/timeserver.sh so the Pi takes its time from this PC"))
    th = ps.get("pi_throttled")
    if th is not None:
        if th & 0x1:
            out.append(_item("Pi power", "bad", "UNDER-VOLTAGE now - the modems will drop out",
                             "use the official 27 W Pi 5 supply and a short cable; a powered USB hub for the modems"))
        elif th & 0x10000:
            out.append(_item("Pi power", "warn", "under-voltage happened since it started (OK now)",
                             "the supply dips under load (modems starting): official 27 W supply / powered USB hub"))
        elif th & 0x4 or th & 0x40000:
            out.append(_item("Pi power", "warn", "the Pi slowed itself down (heat or power)", "check its fan / supply"))
        else:
            out.append(_item("Pi power", "ok", "no under-voltage"))
    t = ps.get("pi_temp")
    if t is not None:
        st = "bad" if t >= 85 else "warn" if t >= 75 else "ok"
        out.append(_item("Pi temperature", st, "%.0f °C" % t, "" if st == "ok" else "check the Pi's fan"))
    return out


def modem_items(sup):
    out = []
    st = modems_state(sup)
    f = field()
    for s in st.get("slots") or []:
        name = s.get("label") or s.get("slot")
        role = s.get("role")
        if not s.get("present"):
            if role:
                out.append(_item(name, "bad", "not found on the USB%s" % (" of the modem box" if pi_on() else ""),
                                 "check its cable and power, then run: sudo python3 modems/doctor.py%s" % (" (on the Pi)" if pi_on() else "")))
            else:
                out.append(_item(name, "info", "not plugged in and no job set"))
            continue
        if not s.get("running"):
            ex = s.get("exit")
            if ex not in STOPPED_BY_US:
                out.append(_item(name, "bad", "plugged in, but its scan stopped with error %s" % ex,
                                 "see its log on the Modems page; Start it again there"))
            else:
                out.append(_item(name, "info", "plugged in, off%s" % (" (job: %s)" % role if role else ""),
                                 "start it on the Modems page"))
            continue
        age = _age(os.path.join(f, SLOT_FILE.get(s.get("slot"), "modem_cells.csv")))
        if age is None:
            out.append(_item(name, "warn", "running, no cells found yet", "give it a few minutes"))
        elif age > 600:
            out.append(_item(name, "warn", "running, but no new cells for %s" % _mins(age),
                             "stop and start it on the Modems page; if it repeats, check its antenna"))
        else:
            out.append(_item(name, "ok", "running (%s) - cells %s ago" % (role or "?", _mins(age))))
    if not pi_on():
        rc, txt = _run(["systemctl", "is-active", "ModemManager"])
        if txt == "active":
            out.append(_item("ModemManager", "warn", "running - it can take the modem ports",
                             "sudo sh setup/modem_ignore.sh"))
        n = len(calyx_devices()) + len(quectel_devices())
        out.append(_item("Modems on this PC's USB", "info", "%d found" % n))
    return out


# --------------------------------------------------------------------------------------------- jobs
def job_items(sup):
    out = []
    jobs = sup.status()
    for k, j in sorted(jobs.items()):
        if k.startswith("m_"):
            continue                                     # shown under Modems
        if not j.get("running") and j.get("exit") not in STOPPED_BY_US:
            out.append(_item(k, "warn", "last run stopped with error %s" % j["exit"],
                             "open its log on the Files / logs page"))
    if sup.running("decode"):
        d = decode_status()
        if d.get("stale"):
            out.append(_item("Decode service", "warn", "running, but its results are not updating",
                             "stop and start it on the Decode page"))
        else:
            out.append(_item("Decode service", "ok", "running - %d cells on its list" % len(d.get("rows") or [])))
    else:
        out.append(_item("Decode service", "info", "off", "start it on the Decode page"))
    if sup.running("df"):
        out.append(_item("DF", "ok", "running"))
    if not out:
        out.append(_item("Tools", "ok", "no errors"))
    return out


# --------------------------------------------------------------------------------------------- software
def software_items():
    if time.time() - _SLOW["t"] < 60 and _SLOW["v"] is not None:
        return _SLOW["v"]
    out = []
    pd = None
    for home in dict.fromkeys([C.user_home(), os.path.expanduser("~")]):
        p = Path(home) / "srsRAN_4G" / "build" / "lib" / "examples" / "pdsch_ue"
        if p.is_file():
            pd = p
            break
    if pd:
        out.append(_item("srsRAN (4G decode)", "ok", str(pd.parent)))
        for helper, what in (("nr_decode", "5G decode"), ("mib_stream", "4G MIB stream")):
            ok = (pd.parent / helper).is_file()
            out.append(_item("%s (%s)" % (helper, what), "ok" if ok else "warn", "built" if ok else "not built",
                             "" if ok else "run setup/ubuntu.sh again"))
    else:
        out.append(_item("srsRAN (4G decode)", "bad", "pdsch_ue not built - 4G and 5G decodes will not run",
                         "run setup/ubuntu.sh"))
    gr = importlib.util.find_spec("gnuradio") is not None
    out.append(_item("GNU Radio + gr-gsm (2G)", "ok" if gr else "warn", "installed" if gr else "not installed - 2G scans will not run",
                     "" if gr else "run setup/ubuntu.sh"))
    cli = shutil.which("bladeRF-cli")
    out.append(_item("bladeRF-cli", "ok" if cli else "warn", cli or "not installed", "" if cli else "run setup/ubuntu.sh"))
    _SLOW.update(t=time.time(), v=out)
    return out


# --------------------------------------------------------------------------------------------- all
def lime_items(sup):
    """LimeSDRs: plugged in, USB 3, software installed, a job that suits it."""
    from dashboard.api.hardware import limes, radio_for
    from sdr.lime import soapy_ok
    ls = limes()
    if not ls:
        return [_item("LimeSDR", "info", "none plugged in (optional - the tools run on the BladeRF)")]
    out = []
    ok, why = soapy_ok()
    if not ok:
        out.append(_item("Lime software", "bad", why, "sudo apt install soapysdr-tools python3-soapysdr "
                                                      "soapysdr-module-lms7 limesuite"))
    for d in ls:
        name = "%s %s" % (d["product"], (d["serial"] or "?")[:8])
        sp = d.get("speed_mbps")
        jobs = {"decode": "decode + scans", "df": "DF", "spare": "spare"}.get(d["role"], "no job set")
        if sp is not None and sp < 5000:
            out.append(_item(name, "warn", "on USB 2 (%d Mb/s) - wide captures will drop samples" % sp,
                             "plug it into a blue USB 3 port"))
        else:
            out.append(_item(name, "ok", "%d receive channel%s (%s), job: %s" % (
                d["rx"], "s" if d["rx"] > 1 else "", "can do DF" if d["rx"] >= 2 else "decode and scans only, no DF",
                jobs)))
        if d["role"] == "df" and d["rx"] < 2:
            out.append(_item(name + " job", "bad", "set to DF but it has only one receive channel",
                             "give it 'decode + scans' in Settings; DF stays on the blade"))
    if not C.list_blades():
        out.append(_item("Which radio", "info", "no BladeRF plugged in: every tool runs on the Lime"))
    else:
        on = [n for n in ("decode", "df") if radio_for(n)[0] == "lime"]
        out.append(_item("Which radio", "info", "on the Lime: %s; the rest on the BladeRF" % " and ".join(on) if on
                         else "everything on the BladeRF (give the Lime a job in Settings to use it)"))
    return out


def gps_items(sup):
    """The ZED-F9R: plugged in, reader running, fix, heading, PC clock against GPS time."""
    from dashboard.api.gps import _present
    from gps import nav as N
    present, run = _present(), sup.running("gps")
    st = N.read_state(field(), max_age=None) or {}
    if not run:
        if present:
            return [_item("GPS", "warn", "the ZED-F9R is plugged in but its reader is stopped",
                          "Start it on the DF page (GPS and heading card)")]
        return [_item("GPS", "info", "ZED-F9R not plugged in - bearings stay relative to the antennas",
                      "plug its USB-C into the mini PC; the reader starts by itself")]
    age = time.time() - float(st.get("t") or 0)
    if age > 10:
        return [_item("GPS", "bad", "the reader is running but has written nothing for %.0f s" % age,
                      "Stop and Start it on the DF page; see the gps log on the Tools page")]
    if not st.get("connected"):
        return [_item("GPS", "bad", st.get("err") or "board not found", "check the USB-C cable; if it says "
                      "permission denied, the dashboard must run with sudo")]
    out = []
    if st.get("sim"):
        out.append(_item("GPS", "info", "SIMULATED drive (the 'simulate' box on the Tools page)"))
    if st.get("fix_ok"):
        out.append(_item("GPS fix", "ok", "%s, %s satellites%s" % (st.get("fix_name"), st.get("sats"),
                         ", ±%.1f m" % st["h_acc_m"] if st.get("h_acc_m") is not None else "")))
    else:
        out.append(_item("GPS fix", "warn", "no fix yet (%s satellites)" % (st.get("sats") or 0),
                         "the GPS antenna needs open sky - on the roof, not inside the van; first fix ~30 s"))
    src = st.get("heading_src") or ""
    if st.get("heading") is not None:
        out.append(_item("Heading", "ok", "%.0f° from %s" % (st["heading"], {"fused": "the GPS + motion sensors",
                         "course": "the direction of travel", "manual": "the one typed in"}.get(src, src))))
    else:
        out.append(_item("Heading", "info", src or "none yet",
                         "drive a few minutes with turns so the F9R calibrates; until then bearings have no compass "
                         "direction while parked (or type a heading in on the DF page)"))
    if not st.get("ubx") and st.get("fix_ok"):
        out.append(_item("GPS messages", "warn", "only NMEA - no fused heading",
                         "the board did not take the settings; unplug and plug it in again"))
    try:
        with open("/etc/udev/rules.d/77-fbs-modem-ignore.rules") as fh:
            ruled = "1546" in fh.read()
    except OSError:
        ruled = False
    if not ruled and not st.get("sim") and shutil.which("ModemManager") and subprocess.run(
            ["systemctl", "is-active", "--quiet", "ModemManager"], timeout=3).returncode == 0:
        out.append(_item("GPS vs ModemManager", "warn", "ModemManager may poke the GPS board and garble it",
                         "run once: sudo sh setup/modem_ignore.sh"))
    off = st.get("clock_offset_s")
    if off is not None and st.get("fix_ok"):
        bad = abs(off) > 1.0
        out.append(_item("PC clock vs GPS", "warn" if bad else "ok", "%+.2f s" % off,
                         "the mini PC clock is off: DF readings get the wrong position when moving. "
                         "Turn on time sync: sudo timedatectl set-ntp true" if bad else ""))
    return out


def check(sup, probe=False):
    if probe:
        probe_blades(sup)
    groups = []
    for name, fn in (("Mini PC", lambda: mini_pc(sup)), ("BladeRF", lambda: blade_items(sup)),
                     ("LimeSDR", lambda: lime_items(sup)),
                     ("Modem box (Pi)", pi_items), ("Modems", lambda: modem_items(sup)),
                     ("GPS", lambda: gps_items(sup)), ("Tools", lambda: job_items(sup)),
                     ("Software", software_items)):
        try:
            items = fn()
        except Exception as e:                           # noqa: BLE001 - one broken check must not hide the rest
            items = [_item(name, "warn", "could not check: %s" % e)]
        groups.append({"name": name, "items": items})
    count = {"ok": 0, "info": 0, "warn": 0, "bad": 0}
    for g in groups:
        for it in g["items"]:
            count[it["status"]] = count.get(it["status"], 0) + 1
    v = {"t": time.time(), "time": time.strftime("%H:%M:%S"), "groups": groups, "count": count,
         "probe_time": time.strftime("%H:%M:%S", time.localtime(_PROBE["t"])) if _PROBE["t"] else None}
    LAST.update(t=time.time(), v=v)
    return v


def summary(sup):
    """Counts for the menu badge: re-checked at most every 30 s."""
    if time.time() - LAST["t"] > 30:
        try:
            check(sup)
        except Exception:                                # noqa: BLE001
            return None
    return (LAST["v"] or {}).get("count")

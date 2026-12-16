"""Self-healing: fixes the rig makes by itself, on top of the watchdog (auto.py), which restarts a wanted job
that died. These catch what the watchdog cannot see:

  stuck job      a modem scan or the decode service still running but silent (no output) -> restart it
  modem re-plug  a modem job that keeps dying while the modem is on the USB -> soft unplug / replug, then the
                 watchdog starts it again
  blade re-plug  the decode service keeps dying while the blade is on the USB -> soft replug of the blade
  hot CPU        85 °C for 15 s -> fan to full (where Linux can set it; back to automatic once cool);
                 92 °C for 15 s -> CPU boost off (it stays off; turn it on on the System page)
  ModemManager   running where the modems are -> stopped (it grabs the modem ports)
  big logs       a tool log over 100 MB -> trimmed to its last 10 MB

Every fix has a cool-down and an hourly limit, so a fault that comes straight back is reported, not looped on.
Each fix is written to HEAL["log"] (shown on the Rig check page) and to the auto log.
It runs every 5 s from the dashboard's background loop and from the Pi agent's (for the Pi's modems).
Turn it off in Settings -> "heal": {"enabled": false} or with the switch on the Rig check page."""
import glob
import os
import subprocess
import time

import core.common as C
from dashboard.api.auto import WATCH
from dashboard.api.base import _auto_note, settings
from dashboard.api.hardware import limes, quectel_devices, radio_for, uses_blade
from dashboard.api.lists import decode_status
from dashboard.api.modems import slot_device
from dashboard.api.pi import pi_on

HEAL = {"log": [], "last": {}, "times": {}, "hot": 0, "next": {}}

STUCK_S = {"m_calyx1": 900, "m_calyx2": 900, "m_quectel": 900, "decode": 300}   # silent this long = stuck
LOG_MAX = 100 * 1024 * 1024
LOG_KEEP = 10 * 1024 * 1024
HOT_C = 92
FAN_C = 85


def enabled():
    return bool((settings().get("heal") or {}).get("enabled", True))


def _may(key, cooldown, per_hour, now):
    """True if the fix `key` may run now (not within its cool-down, under its hourly limit)."""
    if now - HEAL["last"].get(key, 0) < cooldown:
        return False
    recent = [t for t in HEAL["times"].get(key, []) if now - t < 3600]
    HEAL["times"][key] = recent
    if len(recent) >= per_hour:
        if not HEAL.setdefault("limited", {}).get(key):
            HEAL["limited"][key] = True
            _note(key, "gave up for now - fixed %d times in the last hour and it keeps coming back" % per_hour, now)
        return False
    HEAL.setdefault("limited", {}).pop(key, None)
    return True


def _did(key, text, now):
    HEAL["last"][key] = now
    HEAL["times"].setdefault(key, []).append(now)
    _note(key, text, now)


def _note(key, text, now):
    HEAL["log"].append({"t": now, "time": time.strftime("%H:%M:%S", time.localtime(now)), "what": key, "text": text})
    del HEAL["log"][:-50]
    _auto_note("self-heal: %s" % text)


def _every(key, seconds, now):
    """Rate-limit a check itself (some checks run a command)."""
    if now < HEAL["next"].get(key, 0):
        return False
    HEAL["next"][key] = now + seconds
    return True


def usb_replug(usb):
    """Soft unplug / replug of one USB device (needs root): like pulling the cable out and in again."""
    path = "/sys/bus/usb/devices/%s/authorized" % usb
    if not usb or os.geteuid() != 0 or not os.path.exists(path):
        return False
    try:
        with open(path, "w") as fh:
            fh.write("0")
        time.sleep(2)
        with open(path, "w") as fh:
            fh.write("1")
        return True
    except OSError:
        return False


def _restart(sup, name):
    WATCH["healing"] = True                              # stop + start on purpose: the job stays "wanted"
    try:
        sup.stop(name)
        return sup.start(name)
    finally:
        WATCH["healing"] = False


def _restarts(name, now, within=1800):
    return [t for t in WATCH["restarts"].get(name, []) if now - t < within]


# ------------------------------------------------------------------------------------------------- the fixes
def stuck_jobs(sup, now):
    for name in sorted(WATCH["want"]):
        if name not in STUCK_S or not sup.running(name):
            continue
        info = sup.procs.get(name) or {}
        if now - info.get("started", now) < STUCK_S[name]:
            continue
        try:
            silent = now - os.path.getmtime(info["log"])
        except (OSError, KeyError):
            continue
        if name == "decode":
            st = decode_status(raw=True)
            silent = min(silent, now - st.get("t", now)) if st else silent    # stuck only if both are quiet
        if silent < STUCK_S[name] or not _may("stuck " + name, 600, 3, now):
            continue
        msg = _restart(sup, name)
        _did("stuck " + name, "%s was running but silent for %d min - restarted (%s)" % (name, silent // 60, msg), now)


def replug_modems(sup, now):
    if pi_on():
        return                                           # the modems are on the Pi: its agent does this
    for name in ("m_calyx1", "m_calyx2", "m_quectel"):
        if name not in WATCH["want"] or sup.running(name) or len(_restarts(name, now)) < 3:
            continue
        slot = name[2:]
        usb = slot_device(slot) if slot != "quectel" else ((quectel_devices() or [{}])[0].get("usb") or "")
        if not usb or not os.path.exists("/sys/bus/usb/devices/%s" % usb):
            continue                                     # not on the USB: nothing software can do (Rig check says so)
        if not _may("replug " + slot, 1800, 2, now):
            continue
        ok = usb_replug(usb)
        _did("replug " + slot, "%s keeps stopping although it is on the USB - %s at USB %s" %
             (slot, "re-plugged it in software" if ok else "could not re-plug it (needs root)", usb), now)


def replug_blade(sup, now):
    if "decode" not in WATCH["want"] or sup.running("decode") or len(_restarts("decode", now)) < 3:
        return
    if any(sup.running(n) and (uses_blade(n) or n in ("array", "array_check")) for n in list(sup.procs)):
        return                                           # another tool holds a blade: leave the USB alone
    kind, serial = radio_for("decode")
    bl = limes() if kind == "lime" else C.list_blades()
    b = next((x for x in bl if x["serial"] == serial), None) if serial else (bl[0] if bl else None)
    if not b or not _may("replug blade", 1800, 2, now):
        return
    ok = usb_replug(b["usb"])
    _did("replug blade", "the decode service keeps stopping - %s the %s %s… at USB %s" %
         ("re-plugged" if ok else "could not re-plug (needs root)", "LimeSDR" if kind == "lime" else "blade",
          b["serial"][:8], b["usb"]), now)


def cool_cpu(now):
    """Hot: fan to full first (where Linux can set it) at 85 °C, then boost off at 92 °C. The fan goes back to
    automatic once it has been under 70 °C for 5 min (only if self-heal turned it up)."""
    from dashboard import sysmon
    from dashboard.api.system import MON
    t = MON.snapshot().get("cpu_temp")
    if t is None:
        return
    HEAL["warm"] = HEAL.get("warm", 0) + 1 if t >= FAN_C else 0
    HEAL["hot"] = HEAL["hot"] + 1 if t >= HOT_C else 0
    if HEAL["warm"] >= 3 and not HEAL.get("fan_by_heal") and any(f["control"] for f in sysmon.fans()) \
            and _may("fan full", 1800, 3, now):
        msg = sysmon.set_fans_full(True)
        HEAL["fan_by_heal"], HEAL["cool_since"] = True, None
        _did("fan full", "CPU at %.0f °C - %s" % (t, msg), now)
    if HEAL.get("fan_by_heal"):
        if t < 70:
            HEAL["cool_since"] = HEAL.get("cool_since") or now
            if now - HEAL["cool_since"] > 300:
                HEAL["fan_by_heal"] = False
                _note("fan full", "CPU back to %.0f °C - %s" % (t, sysmon.set_fans_full(False)), now)
        else:
            HEAL["cool_since"] = None
    if HEAL["hot"] < 3 or not sysmon.boost_state() or not _may("hot cpu", 3600, 2, now):
        return
    msg = sysmon.set_boost(False)
    _did("hot cpu", "CPU at %.0f °C - %s. Turn boost back on on the System page when it is cooler" % (t, msg), now)


def stop_modemmanager(now):
    if pi_on() or not _every("mm", 60, now):
        return
    if not glob.glob("/sys/bus/usb/devices/*/ttyUSB*") and not glob.glob("/sys/bus/usb/devices/*/*/ttyUSB*"):
        return                                           # no modems on this computer
    try:
        act = subprocess.run(["systemctl", "is-active", "ModemManager"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return
    if act != "active" or os.geteuid() != 0 or not _may("modemmanager", 3600, 2, now):
        return
    r = subprocess.run(["systemctl", "stop", "ModemManager"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=20)
    _did("modemmanager", "ModemManager was running and can take the modem ports - %s "
         "(to stop it for good: sudo sh setup/modem_ignore.sh)" % ("stopped it" if r.returncode == 0 else "could not stop it"), now)


def trim_logs(sup, now):
    if not _every("logs", 600, now):
        return
    for path in glob.glob(os.path.join(sup.logdir, "*.log")):
        try:
            size = os.path.getsize(path)
            if size <= LOG_MAX:
                continue
            with open(path, "r+b") as fh:
                fh.seek(size - LOG_KEEP)
                tail = fh.read()
                cut = tail.find(b"\n") + 1
                fh.seek(0)
                fh.write(b"=== older lines trimmed by self-heal ===\n" + tail[cut:])
                fh.truncate()
        except OSError:
            continue
        _did("logs", "%s was %d MB - kept its last 10 MB" % (os.path.basename(path), size // 1048576), now)


def heal_tick(sup, now=None, pc=True):
    """pc=False on the Pi agent: only the modem fixes (no blade, no CPU boost there)."""
    if not enabled():
        return
    now = now or time.time()
    fixes = [lambda: stuck_jobs(sup, now), lambda: replug_modems(sup, now), lambda: stop_modemmanager(now),
             lambda: trim_logs(sup, now)]
    if pc:
        fixes += [lambda: replug_blade(sup, now), lambda: cool_cpu(now)]
    for fix in fixes:
        try:
            fix()
        except Exception as e:                           # noqa: BLE001 - one broken fix must not stop the others
            _auto_note("self-heal error: %s" % e)


def heal_state():
    return {"enabled": enabled(), "log": HEAL["log"][-20:]}

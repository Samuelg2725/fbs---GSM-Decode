"""Mini PC numbers for the page: CPU, memory, temperature, each tool's CPU, the blade's temperature."""
import glob
import os
import subprocess
import time


CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100

# ----------------------------------------------------------------------------- system + process stats (/proc)
_last_cpu = [None]



def _cpu_snapshot():
    with open("/proc/stat") as fh:
        vals = list(map(int, fh.readline().split()[1:]))
    idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
    return sum(vals), idle



def cpu_percent():
    try:
        total, idle = _cpu_snapshot()
    except OSError:
        return None
    if _last_cpu[0] is None:
        _last_cpu[0] = (total, idle)
        return None
    t0, i0 = _last_cpu[0]
    _last_cpu[0] = (total, idle)
    dt = total - t0
    return round(100.0 * (1 - (idle - i0) / dt), 1) if dt > 0 else None



def mem_mb():
    d = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, rest = line.partition(":")
                d[k] = int(rest.strip().split()[0])         # kB
    except OSError:
        return None, None
    total = d.get("MemTotal", 0)
    avail = d.get("MemAvailable", d.get("MemFree", 0))
    return round(total / 1024), round((total - avail) / 1024)



def _read_int(path):
    try:
        return int(open(path).read().strip())
    except (OSError, ValueError):
        return None



def cpu_temp():
    """Package temperature of the mini PC's CPU. Tries hwmon first (Intel coretemp / AMD k10temp expose it there,
    where many boxes have no /sys/class/thermal zone at all), then falls back to thermal_zone, preferring a CPU
    zone over an ambient one. Returns °C or None."""
    # hwmon: pick the CPU chip, then its "Package id 0" / "Tctl" / "Tdie" input if labelled, else the first input.
    for hw in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            name = open(os.path.join(hw, "name")).read().strip().lower()
        except OSError:
            continue
        if name not in ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu", "acpitz", "x86_pkg_temp"):
            continue
        inputs = sorted(glob.glob(os.path.join(hw, "temp*_input")))
        pick = None
        for ti in inputs:
            try:
                lbl = open(ti.replace("_input", "_label")).read().strip().lower()
            except OSError:
                lbl = ""
            if any(k in lbl for k in ("package", "tctl", "tdie")):
                pick = ti
                break
        pick = pick or (inputs[0] if inputs else None)
        v = _read_int(pick) if pick else None
        if v is not None:
            return round(v / 1000.0, 1)
    # thermal_zone fallback, CPU/package zones first
    zones = sorted(glob.glob("/sys/class/thermal/thermal_zone*"))

    def is_cpu(z):
        try:
            t = open(os.path.join(z, "type")).read().strip().lower()
        except OSError:
            t = ""
        return any(k in t for k in ("x86_pkg", "cpu", "coretemp", "soc", "tctl"))

    for z in sorted(zones, key=lambda z: 0 if is_cpu(z) else 1):
        v = _read_int(os.path.join(z, "temp"))
        if v is not None:
            return round(v / 1000.0, 1)
    return None



_proc_cpu = {}                                          # pid -> (jiffies, wallclock) for %CPU between polls



def proc_cpu(pid):
    try:
        with open("/proc/%d/stat" % pid) as fh:
            parts = fh.read().split()
        used = int(parts[13]) + int(parts[14])          # utime + stime (jiffies)
    except (OSError, ValueError, IndexError):
        _proc_cpu.pop(pid, None)
        return None
    now = time.time()
    prev = _proc_cpu.get(pid)
    _proc_cpu[pid] = (used, now)
    if not prev:
        return None
    u0, t0 = prev
    dt = now - t0
    return round(100.0 * (used - u0) / CLK / dt, 1) if dt > 0 else None



def blade_temp(probe=True, cache=[0.0, None, 0.0]):     # noqa: B006  [last_probe, value, value_time]
    """BladeRF RFIC/FPGA temperature in °C. bladeRF-cli opens the device exclusively, so it can only be read when
    nothing else is using the blade; while a scan or Direction find holds it we return the last reading if it is
    still recent, else None. Probing is capped to once per 10 s. Needs libbladeRF on LD_LIBRARY_PATH (the earlier
    version left it off, so bladeRF-cli could not load its library and the field always read '-')."""
    if not probe:
        return cache[1] if time.time() - cache[2] < 90 else None
    if time.time() - cache[0] < 10:
        return cache[1]
    cache[0] = time.time()
    env = dict(os.environ)
    env["LD_LIBRARY_PATH"] = "/usr/local/lib" + (
        ":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    try:
        out = subprocess.run(["bladeRF-cli", "-e", "print temperature"], capture_output=True, text=True,
                             timeout=4, env=env).stdout
        for tok in out.replace(",", " ").split():
            try:
                v = float(tok)
            except ValueError:
                continue
            if -20.0 <= v <= 120.0:                     # a real temperature, not a serial number in the banner
                cache[1], cache[2] = round(v, 1), time.time()
                return cache[1]
    except (OSError, subprocess.SubprocessError):
        pass
    cache[1] = None
    return None

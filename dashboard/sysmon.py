#!/usr/bin/env python3
"""System monitor for the dashboard's System page - the same numbers htop shows, read straight from Linux
(/proc and /sys), sampled in a background thread every SAMPLE_S seconds so the page and a history graph always
have fresh data whether or not anybody is looking.

  * every CPU thread's busy % (user / system / nice / iowait split), its clock (MHz) and the whole-PC total;
  * load average, uptime, memory and swap (used / cached / total);
  * temperatures from every sensor the kernel exposes (CPU package, NVMe, GPU, Wi-Fi ...);
  * CPU package power in watts when the chip exposes an energy counter (AMD/Intel RAPL via powercap, or the
    APU's own amdgpu power sensor);
  * a process list like htop's (PID, user, CPU %, memory, which CPU it ran on last, state, command);
  * per field tool, its TRUE CPU: the tool and every program it started (srsRAN, gr-gsm, decode workers ...),
    found through the tool's session id - a tool's own process alone under-reads badly;
  * a 10-minute history (total CPU, per-thread CPU, temperature, power, memory) for the graphs;
  * CPU boost on/off (cpufreq boost): off = cooler and less battery for a little less speed.

Nothing here needs extra packages. Missing sensors just come back as None.
"""
import glob
import os
import pwd
import threading
import time
from collections import deque

SAMPLE_S = 2.0
HISTORY_S = 600
CLK = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
PAGE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096


def _read(path, default=None):
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return default


def _read_int(path):
    v = _read(path)
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------------------------- CPU
def _proc_stat():
    """{"cpu": [fields], "cpu0": [...], ...} from /proc/stat (jiffies)."""
    out = {}
    try:
        with open("/proc/stat") as fh:
            for line in fh:
                if not line.startswith("cpu"):
                    break
                parts = line.split()
                out[parts[0]] = [int(v) for v in parts[1:]]
    except OSError:
        pass
    return out


def _busy_split(a, b):
    """CPU use between two /proc/stat rows -> dict of percentages (total, user, system, nice, iowait)."""
    d = [y - x for x, y in zip(a, b)]
    while len(d) < 8:
        d.append(0)
    user, nice, system, idle, iowait, irq, softirq, steal = d[:8]
    total = sum(d[:8]) or 1
    busy = total - idle - iowait

    def pct(v):
        return round(100.0 * v / total, 1)
    return {"total": pct(busy), "user": pct(user), "system": pct(system + irq + softirq), "nice": pct(nice),
            "iowait": pct(iowait), "steal": pct(steal)}


def cpu_freqs():
    """Current clock of every CPU thread in MHz (None where cpufreq is not exposed)."""
    out = []
    for i in range(os.cpu_count() or 1):
        khz = _read_int("/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq" % i)
        out.append(round(khz / 1000) if khz else None)
    if not any(out):                                   # no cpufreq: /proc/cpuinfo "cpu MHz" lines
        try:
            mhz = [float(l.split(":")[1]) for l in open("/proc/cpuinfo") if l.lower().startswith("cpu mhz")]
            if mhz:
                out = [round(m) for m in mhz]
        except (OSError, ValueError, IndexError):
            pass
    return out


def cpu_model():
    try:
        for line in open("/proc/cpuinfo"):
            if line.lower().startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return ""


def physical_cores():
    """Real cores (not threads): distinct (package, core id) pairs, else None."""
    seen = set()
    for d in glob.glob("/sys/devices/system/cpu/cpu[0-9]*/topology"):
        core = _read(os.path.join(d, "core_id"))
        pkg = _read(os.path.join(d, "physical_package_id"))
        if core is not None:
            seen.add((pkg, core))
    return len(seen) or None


def boost_state():
    """True/False if CPU boost can be read (cpufreq boost or amd-pstate), else None."""
    for p in ("/sys/devices/system/cpu/cpufreq/boost", "/sys/devices/system/cpu/amd_pstate/cpb_boost"):
        v = _read(p)
        if v in ("0", "1"):
            return v == "1"
    v = _read("/sys/devices/system/cpu/intel_pstate/no_turbo")
    if v in ("0", "1"):
        return v == "0"
    return None


def set_boost(on):
    """Switch CPU boost on/off (needs root). Returns a message."""
    for p, val in (("/sys/devices/system/cpu/cpufreq/boost", "1" if on else "0"),
                   ("/sys/devices/system/cpu/amd_pstate/cpb_boost", "1" if on else "0"),
                   ("/sys/devices/system/cpu/intel_pstate/no_turbo", "0" if on else "1")):
        if os.path.exists(p):
            try:
                with open(p, "w") as fh:
                    fh.write(val)
                return "CPU boost %s" % ("on" if on else "off (cooler, less power, a little slower)")
            except OSError as e:
                return "could not change CPU boost: %s (the dashboard must run with sudo)" % e
    return "this PC does not expose a CPU boost switch"


def platform_profile():
    """(current, choices) of the firmware power profile (e.g. low-power / balanced / performance), or (None, [])."""
    cur = _read("/sys/firmware/acpi/platform_profile")
    choices = (_read("/sys/firmware/acpi/platform_profile_choices") or "").split()
    return cur, choices


def set_platform_profile(name):
    cur, choices = platform_profile()
    if name not in choices:
        return "unknown power profile %r (choices: %s)" % (name, " ".join(choices) or "none")
    try:
        with open("/sys/firmware/acpi/platform_profile", "w") as fh:
            fh.write(name)
        return "power profile set to %s" % name
    except OSError as e:
        return "could not set the power profile: %s" % e


# ------------------------------------------------------------------------------------------- sensors
def temperatures():
    """Every temperature sensor -> list of {chip, label, c, high, crit}; CPU package first."""
    out = []
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        chip = _read(os.path.join(d, "name"), "?")
        for f in sorted(glob.glob(os.path.join(d, "temp*_input"))):
            v = _read_int(f)
            if v is None:
                continue
            base = f[:-len("_input")]
            label = _read(base + "_label") or os.path.basename(base)
            hi, crit = _read_int(base + "_max"), _read_int(base + "_crit")
            out.append({"chip": chip, "label": label, "c": round(v / 1000.0, 1),
                        "high": round(hi / 1000.0) if hi else None, "crit": round(crit / 1000.0) if crit else None})
    if not out:
        for z in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
            v = _read_int(os.path.join(z, "temp"))
            if v is not None:
                out.append({"chip": _read(os.path.join(z, "type"), "zone"), "label": os.path.basename(z),
                            "c": round(v / 1000.0, 1), "high": None, "crit": None})
    cpu_chips = ("k10temp", "coretemp", "zenpower", "cpu_thermal", "x86_pkg_temp", "acpitz")
    out.sort(key=lambda t: (t["chip"] not in cpu_chips, not t["label"].lower().startswith(("tctl", "package", "tdie"))))
    return out


FAN_SAVED = {}          # pwm path -> its pwm*_enable mode before we set full speed (restored after)


def fans():
    """Every fan the PC shows to Linux -> [{chip, label, rpm, pwm (0-255 or None), control}].
    control = the PWM file software may write (needs root and a driver that allows it), else None:
    then the BIOS runs the fan and only the BIOS fan setting changes it."""
    out = []
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        chip = _read(os.path.join(d, "name"), "?")
        idx = set()
        for f in glob.glob(os.path.join(d, "fan*_input")):
            idx.add(os.path.basename(f)[3:-len("_input")])
        for f in glob.glob(os.path.join(d, "pwm[0-9]")):
            idx.add(os.path.basename(f)[3:])
        for i in sorted(idx):
            pwm = os.path.join(d, "pwm%s" % i)
            ctrl = pwm if (os.path.exists(pwm) and os.path.exists(pwm + "_enable") and os.geteuid() == 0) else None
            out.append({"chip": chip, "label": _read(os.path.join(d, "fan%s_label" % i)) or "fan %s" % i,
                        "rpm": _read_int(os.path.join(d, "fan%s_input" % i)),
                        "pwm": _read_int(pwm) if os.path.exists(pwm) else None, "control": ctrl,
                        "full": pwm in FAN_SAVED})
    return out


def set_fans_full(on):
    """Fans to full speed (on) or back to how they were (off). Returns a message."""
    ctrl = [f["control"] for f in fans() if f["control"]]
    if not ctrl:
        return ("this PC's fan is run by its BIOS - Linux cannot set it. Set the BIOS fan mode to Performance / "
                "Full (press Del or F2 while it boots)")
    done = 0
    for pwm in ctrl:
        try:
            if on:
                if pwm not in FAN_SAVED:
                    FAN_SAVED[pwm] = _read(pwm + "_enable", "2")
                with open(pwm + "_enable", "w") as fh:
                    fh.write("1")                        # 1 = manual
                with open(pwm, "w") as fh:
                    fh.write("255")
            else:
                with open(pwm + "_enable", "w") as fh:
                    fh.write(FAN_SAVED.pop(pwm, "2") or "2")   # back to its own (automatic) control
            done += 1
        except OSError:
            continue
    if not done:
        return "could not set the fan (the dashboard must run with sudo, or the BIOS keeps control of it)"
    return "fan%s %s" % ("s" if done > 1 else "", "at full speed" if on else "back on automatic")


def cpu_temp(temps=None):
    temps = temperatures() if temps is None else temps
    for t in temps:
        if t["chip"] in ("k10temp", "coretemp", "zenpower", "cpu_thermal", "x86_pkg_temp"):
            return t["c"]
    return temps[0]["c"] if temps else None


class PowerMeter(object):
    """CPU package power (W): RAPL energy counter via powercap (AMD Zen and Intel), or the APU's amdgpu power
    sensor. None when the PC exposes neither (or the dashboard is not root - the energy counter is root-only)."""

    def __init__(self):
        self.rapl = None
        for d in sorted(glob.glob("/sys/class/powercap/*rapl*:0")) + sorted(glob.glob("/sys/class/powercap/*rapl*")):
            if os.path.exists(os.path.join(d, "energy_uj")):
                self.rapl = d
                break
        self.gpu = None
        for d in glob.glob("/sys/class/hwmon/hwmon*"):
            if _read(os.path.join(d, "name")) == "amdgpu":
                for f in ("power1_average", "power1_input"):
                    if os.path.exists(os.path.join(d, f)):
                        self.gpu = os.path.join(d, f)
        self.last = None
        self.source = "RAPL package" if self.rapl else ("APU sensor" if self.gpu else None)

    def watts(self):
        if self.rapl:
            e = _read_int(os.path.join(self.rapl, "energy_uj"))
            now = time.time()
            if e is not None:
                prev, self.last = self.last, (e, now)
                if prev and now > prev[1]:
                    de = e - prev[0]
                    if de < 0:                         # counter wrapped
                        de += _read_int(os.path.join(self.rapl, "max_energy_range_uj")) or 0
                    return round(de / 1e6 / (now - prev[1]), 1)
                return None
        if self.gpu:
            v = _read_int(self.gpu)
            return round(v / 1e6, 1) if v else None
        return None


# ------------------------------------------------------------------------------------------- memory
def memory():
    d = {}
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, _, rest = line.partition(":")
                d[k] = int(rest.strip().split()[0])
    except (OSError, ValueError, IndexError):
        return {}
    mb = lambda k: round(d.get(k, 0) / 1024)          # noqa: E731
    total, avail = mb("MemTotal"), mb("MemAvailable") or mb("MemFree")
    cached = mb("Cached") + mb("Buffers") + mb("SReclaimable")
    return {"total_mb": total, "used_mb": total - avail, "cached_mb": cached, "avail_mb": avail,
            "swap_total_mb": mb("SwapTotal"), "swap_used_mb": mb("SwapTotal") - mb("SwapFree")}


# ------------------------------------------------------------------------------------------- processes
_USERS = {}


def _user(uid):
    if uid not in _USERS:
        try:
            _USERS[uid] = pwd.getpwuid(uid).pw_name
        except (KeyError, OverflowError):
            _USERS[uid] = str(uid)
    return _USERS[uid]


def _proc_list():
    """Every process -> {pid: dict(ppid, sid, state, jiffies, rss_mb, cpu_last, nice, threads, name, cmd, uid)}."""
    out = {}
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        pid = int(name)
        try:
            with open("/proc/%d/stat" % pid) as fh:
                raw = fh.read()
            st = os.stat("/proc/%d" % pid)
        except OSError:
            continue
        try:
            comm = raw[raw.index("(") + 1:raw.rindex(")")]
            f = raw[raw.rindex(")") + 2:].split()
            # f[0]=state f[1]=ppid f[3]=session f[11]=utime f[12]=stime f[16]=nice f[17]=threads f[21]=rss f[36]=cpu
            rec = {"pid": pid, "ppid": int(f[1]), "sid": int(f[3]), "state": f[0], "jiffies": int(f[11]) + int(f[12]),
                   "nice": int(f[16]), "threads": int(f[17]), "rss_mb": round(int(f[21]) * PAGE / 1048576.0, 1),
                   "cpu_last": int(f[36]) if len(f) > 36 else None, "name": comm, "uid": st.st_uid}
        except (ValueError, IndexError):
            continue
        out[pid] = rec
    return out


def _cmdline(pid, fallback):
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            c = fh.read().replace(b"\0", b" ").decode(errors="replace").strip()
        return c or "[%s]" % fallback
    except OSError:
        return "[%s]" % fallback


# ------------------------------------------------------------------------------------------- monitor
class SysMon(object):
    """Background sampler. snapshot() returns the latest numbers; history() the last HISTORY_S seconds."""

    def __init__(self, sample_s=SAMPLE_S):
        self.sample_s = sample_s
        self.lock = threading.Lock()
        self.prev_stat = None
        self.prev_procs = {}
        self.prev_t = None
        self.power = PowerMeter()
        self.latest = {}
        self.procs = []
        self.proc_by_pid = {}
        self.hist = deque(maxlen=int(HISTORY_S / sample_s) + 2)
        self.ncpu = os.cpu_count() or 1
        self.model = cpu_model()
        self.cores = physical_cores()
        self._thread = None
        self._stop = False

    def start(self):
        if self._thread is None:
            self.sample()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def stop(self):
        self._stop = True

    def _run(self):
        while not self._stop:
            time.sleep(self.sample_s)
            try:
                self.sample()
            except Exception:                         # noqa: BLE001 - the monitor must never die
                pass

    def sample(self):
        now = time.time()
        stat = _proc_stat()
        procs = _proc_list()
        per, total = [], None
        if self.prev_stat:
            for i in range(self.ncpu):
                k = "cpu%d" % i
                if k in stat and k in self.prev_stat:
                    per.append(_busy_split(self.prev_stat[k], stat[k]))
            if "cpu" in stat and "cpu" in self.prev_stat:
                total = _busy_split(self.prev_stat["cpu"], stat["cpu"])
        dt = (now - self.prev_t) if self.prev_t else None
        plist = []
        for pid, p in procs.items():
            q = self.prev_procs.get(pid)
            cpu = None
            if q is not None and dt:
                cpu = round(100.0 * (p["jiffies"] - q["jiffies"]) / CLK / dt, 1)
            p["cpu"] = cpu
            plist.append(p)
        temps = temperatures()
        mem = memory()
        try:
            load = list(os.getloadavg())
        except OSError:
            load = [None, None, None]
        up = _read("/proc/uptime")
        snap = {
            "t": now, "ncpu": self.ncpu, "cores": self.cores, "model": self.model,
            "total": total, "per_cpu": per, "freq_mhz": cpu_freqs(), "load": [round(x, 2) for x in load if x is not None],
            "uptime_s": int(float(up.split()[0])) if up else None, "mem": mem, "temps": temps,
            "cpu_temp": cpu_temp(temps), "power_w": self.power.watts(), "power_src": self.power.source,
            "boost": boost_state(), "profile": platform_profile()[0], "profiles": platform_profile()[1],
            "fans": fans(),
            "tasks": len(procs), "threads": sum(p["threads"] for p in procs.values()),
            "running": sum(1 for p in procs.values() if p["state"] == "R"),
        }
        with self.lock:
            self.prev_stat, self.prev_procs, self.prev_t = stat, procs, now
            self.latest = snap
            self.procs = plist
            self.proc_by_pid = procs
            if total is not None:
                self.hist.append({"t": round(now, 1), "cpu": total["total"],
                                  "per": [c["total"] for c in per], "temp": snap["cpu_temp"],
                                  "power": snap["power_w"], "mem": mem.get("used_mb")})
        return snap

    def snapshot(self):
        with self.lock:
            return dict(self.latest)

    def history(self):
        with self.lock:
            return list(self.hist)

    def top(self, n=60, sort="cpu"):
        """The busiest processes, htop-style rows."""
        with self.lock:
            plist = list(self.procs)
        key = {"cpu": lambda p: -(p["cpu"] or 0), "mem": lambda p: -p["rss_mb"], "pid": lambda p: p["pid"]}.get(
            sort, lambda p: -(p["cpu"] or 0))
        plist.sort(key=key)
        out = []
        for p in plist[:n]:
            out.append({"pid": p["pid"], "user": _user(p["uid"]), "cpu": p["cpu"], "mem_mb": p["rss_mb"],
                        "on_cpu": p["cpu_last"], "state": p["state"], "nice": p["nice"], "threads": p["threads"],
                        "cmd": _cmdline(p["pid"], p["name"])[:200]})
        return out

    def tree_cpu(self, pid):
        """CPU % and memory of a tool AND everything it started: the tools run in their own session (the
        dashboard starts them with start_new_session), so every process with that session id belongs to it.
        -> {"cpu", "mem_mb", "procs": [(pid, name, cpu), ...]} or None."""
        with self.lock:
            plist = list(self.procs)
        mine = [p for p in plist if p["sid"] == pid or p["pid"] == pid]
        if not mine:
            return None
        cpu = sum(p["cpu"] or 0 for p in mine)
        return {"cpu": round(cpu, 1), "mem_mb": round(sum(p["rss_mb"] for p in mine), 1), "n": len(mine),
                "procs": sorted(((p["pid"], p["name"], p["cpu"]) for p in mine), key=lambda x: -(x[2] or 0))[:8]}


if __name__ == "__main__":                            # quick look from a terminal
    m = SysMon(1.0).start()
    time.sleep(1.2)
    m.sample()
    s = m.snapshot()
    print("CPU %s  threads %d  cores %s  load %s  temp %s  power %s W" % (
        s["total"], s["ncpu"], s["cores"], s["load"], s["cpu_temp"], s["power_w"]))
    for i, c in enumerate(s["per_cpu"]):
        print("  cpu%-2d %5.1f%%  %s MHz" % (i, c["total"], (s["freq_mhz"] + [None] * 64)[i]))
    for p in m.top(8):
        print("  %6d %-8s %5s%% %7.1f MB  %s" % (p["pid"], p["user"], p["cpu"], p["mem_mb"], p["cmd"][:70]))

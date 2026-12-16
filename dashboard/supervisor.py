"""Starts and stops the tools as separate processes, one log file each; stops tools an earlier dashboard left running."""
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time

import core.common as C
import dashboard.api as W
import dashboard.terminal as DB
from dashboard.logs.timings import _med
from dashboard.state import HERE
from dashboard.stats import proc_cpu
from dashboard.status import _CAL_TECH, _freq_rows, _scanned_std, _wifi_bursts, freq_label
from dashboard.tools import TOOLS, build_cmd


# --------------------------------------------------------------------------------------------- the supervisor
class Supervisor(object):
    """Starts and stops the field tools as child processes and tracks them. Each tool writes to ~/field as it
    does from the command line; we just launch it and read the files back."""

    def __init__(self, field, spacing):
        self.field = field
        self.spacing = spacing
        self.logdir = os.path.join(field, "dashboard_logs")
        os.makedirs(self.logdir, exist_ok=True)
        self.auto_target = os.path.join(field, "df_target.json")       # written by modem --pick
        self.manual_target = os.path.join(field, "df_target_manual.json")
        self.df_mode = "auto"                                          # "auto", "manual" (a cell), "freq" or "wifi"
        self.freq_target = None                                        # 2G/3G/5G cell: {"tech","chan","id",...}
        self.wifi_target = None                                        # {"mac", "channel", "band", "ssid"}
        self.procs = {}                                                # name -> {proc, started, log}
        self.lock = threading.Lock()
        self.t0 = time.time()                                          # session start - older SDR decodes don't count
        self.df_opts = None

    def df_target_path(self):
        return self.manual_target if self.df_mode == "manual" else self.auto_target

    def spec(self, name, targets="", opts=None):
        """The command for each tool. DF follows the current target file; everything else is built from the tool
        registry (base + the target box + the option tick boxes). Returns (cmd, error)."""
        if name == "df" and self.df_mode == "wifi" and self.wifi_target:
            # MAC-gated Wi-Fi DF: decode the channel, take the bearing only from the target MAC's frames
            # (802.11b beacons + OFDM on 2.4 GHz, OFDM on 5 GHz), save its bursts' IQ on lock for the recording.
            # "continuous" = --stream: the radio never stops, a 2 s rolling buffer is decoded behind it by
            # worker processes (falls back to record-decode-repeat by itself if the stream cannot start).
            w = self.wifi_target
            return [sys.executable, "df/blade.py", "--channel", str(w["channel"]), "--band", w["band"],
                    "--mac", w["mac"], "--spacing", str(self.spacing), "--secs", "0.1",
                    "--average", str((opts or {}).get("average") or 5), "--timing", "--save-iq", "lock"] + (
                    ["--stream", "--buffer", "2", "--workers", str(w.get("workers") or 4)] if w.get("stream", True)
                    else []) + (
                    ["--ofdm-only"] if w.get("ofdm_only") else []) + ["--cal-file", self.cal_path()], None
        if name == "df" and self.df_mode == "freq" and self.freq_target:
            # 2G / 5G cell: frequency-mode DF on its channel (the SDR has no BSIC / NR-PCI gate yet, so the
            # strongest signal on that channel wins; 2G is narrowed to its own 200 kHz channel).
            f = self.freq_target
            if f["tech"] == "UMTS":
                # one-NodeB DF: only this PSC's own CPICH feeds the bearing (no PSC = strongest on the UARFCN)
                return [sys.executable, "df/blade.py", "--uarfcn", str(f["chan"])] + (
                    ["--psc", str(f["id"]), "--secs", "0.1", "--average", str((opts or {}).get("average") or 5),
                     "--timing"] if f.get("id") is not None else ["--secs", "0.2"]) + [
                    "--spacing", str(self.spacing), "--cal-file", self.cal_path()], None
            if f["tech"] == "NR" and f.get("id") is not None:
                # one-gNB DF: only this PCI's own SS/PBCH blocks feed the bearing, every block logged per beam
                # continuous: the radio never stops; the gNB is found once, then every burst set is followed
                return [sys.executable, "df/blade.py", "--nr-arfcn", str(f["chan"]), "--pci", str(f["id"]),
                        "--stream", "--buffer", "2",
                        "--spacing", str(self.spacing), "--secs", "0.2", "--average",
                        str((opts or {}).get("average") or 5), "--timing", "--cal-file", self.cal_path()], None
            if f["tech"] == "GSM" and f.get("id") is not None:
                # one-BTS DF: only this BSIC's own SCH + FCCH bursts feed the bearing
                # continuous: the radio never stops; the cell is found once then followed burst by burst
                # (falls back to record-decode-repeat by itself if the stream cannot start)
                return [sys.executable, "df/blade.py", "--arfcn", str(f["chan"]), "--bsic", str(f["id"]),
                        "--stream", "--buffer", "2",
                        "--spacing", str(self.spacing), "--secs", "0.25", "--average",
                        str((opts or {}).get("average") or 5), "--timing", "--cal-file", self.cal_path()], None
            return [sys.executable, "df/blade.py", "--arfcn" if f["tech"] == "GSM" else "--nr-arfcn", str(f["chan"]),
                    "--spacing", str(self.spacing), "--secs", "0.2", "--cal-file", self.cal_path()], None
        if name == "df":
            # save the target's raw IQ on lock (rate-limited, pruned) so a recording always carries the
            # ground-truth samples for the cell being direction-found - the evidence for a congested-channel hit.
            return [sys.executable, "df/blade.py", "--watch-target", self.df_target_path(),
                    "--spacing", str(self.spacing), "--secs", "0.5", "--average", str((opts or {}).get("average")
                    or 5), "--timing", "--save-iq", "lock"] + (
                    ["--bw-rb", str(opts["bw"])] if (opts or {}).get("bw") else []) + [
                    "--cal-file", self.cal_path()], None
        cmd, err = W.spec_extra(self, name)
        if cmd is not None or err is not None:
            return cmd, err
        cmd, err = build_cmd(self, name, targets, opts)
        return cmd, err

    def start(self, name, targets="", opts=None):
        if name == "df":
            self.df_opts = opts
        cmd, err = self.spec(name, targets, opts)
        if err:
            return err
        if cmd is None:
            return "unknown tool %s" % name
        if name == "df":
            cmd = cmd + W.df_gain_args(self, cmd)
        with self.lock:
            if self.running(name):
                return "%s already running" % name
            busy = W.blade_conflict(self, name)
            if busy:
                return "the blade is in use by %s - stop it first (or give each blade a role in Settings)" % busy
            logpath = os.path.join(self.logdir, "%s.log" % name)
            logf = open(logpath, "ab", buffering=0)
            logf.write(("\n=== %s  start: %s ===\n" % (C.utc_iso(), " ".join(cmd))).encode())
            # HOME = the real user's home (the same one field_dir() resolves to), so a tool's default ~/field
            # output lands where the dashboard reads it. Under `sudo python3 dashboard/server.py` sudo sets HOME=/root, so
            # a tool expanding ~/field wrote to /root/field while the dashboard read /home/<user>/field and the
            # result tables stayed empty. Pin them to the same place.
            env = dict(os.environ, LD_LIBRARY_PATH=os.environ.get("LD_LIBRARY_PATH", "/usr/local/lib"),
                       HOME=C.user_home(), STATUS_LINES="1", PYTHONUNBUFFERED="1")  # flush lines for a live terminal
            for k in ("FBS_BLADE", "SDR", "LIME_ARGS"):
                env.pop(k, None)
            if W.uses_blade(name):
                kind, serial = W.radio_for(name)
                if kind == "lime":                                     # a LimeSDR has this job (sdr/lime.py)
                    env["SDR"] = "lime"
                    if serial:
                        env["LIME_ARGS"] = "serial=%s" % serial
                elif serial:
                    env["FBS_BLADE"] = serial                          # the blade picked for this role (Settings)
            try:
                proc = subprocess.Popen(cmd, cwd=HERE, stdout=logf, stderr=subprocess.STDOUT, env=env,
                                        start_new_session=True)
            except OSError as e:
                logf.close()
                return "could not start %s: %s" % (name, e)
            self.procs[name] = {"proc": proc, "started": time.time(), "log": logpath, "logf": logf}
            return "started %s" % name

    def stop(self, name):
        with self.lock:
            info = self.procs.get(name)
            if not info:
                return "%s not running" % name
            proc = info["proc"]
            try:
                # SIGINT = Ctrl-C: the tools catch it and print their summary table before exiting, exactly as
                # they do from the command line. (SIGTERM would kill them before the summary.)
                os.killpg(os.getpgid(proc.pid), signal.SIGINT)
            except (OSError, ProcessLookupError):
                pass
        for _ in range(80):                                          # give it up to ~8 s to print its summary
            if proc.poll() is not None:
                break
            time.sleep(0.1)
        if proc.poll() is None:                                      # still going: escalate TERM then KILL
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(os.getpgid(proc.pid), sig)
                except (OSError, ProcessLookupError):
                    pass
                for _ in range(20):
                    if proc.poll() is not None:
                        break
                    time.sleep(0.1)
                if proc.poll() is not None:
                    break
        with self.lock:
            info = self.procs.pop(name, None)
            if info:
                try:
                    info["logf"].close()
                except OSError:
                    pass
        return "stopped %s" % name

    def running(self, name):
        info = self.procs.get(name)
        return bool(info and info["proc"].poll() is None)

    def status(self):
        out = {}
        for name in [t["k"] for t in TOOLS] + ["df"] + W.extra_jobs():
            info = self.procs.get(name)
            if info and info["proc"].poll() is None:
                out[name] = {"running": True, "uptime": round(time.time() - info["started"]),
                             "cpu": proc_cpu(info["proc"].pid), "pid": info["proc"].pid}
            else:
                out[name] = {"running": False, "uptime": 0, "cpu": None,
                             "exit": (info["proc"].poll() if info else None)}
        return out

    def set_manual_target(self, cell):
        """Write the manually chosen cell as the DF target and switch DF to follow the manual file."""
        import core.df_target as df_target
        shaped = {"pci": cell.get("pci"), "earfcn": cell.get("earfcn"), "mhz": None, "offset": None,
                  "timing_ms": None, "mib": None, "ports": None, "mib_hex": None, "sib1_hex": None,
                  "status": "manual", "band": None,
                  "ident": {"cell_id": cell.get("cell_id"), "operator": cell.get("operator")}}
        fp = df_target.fingerprint(shaped, source="dashboard", radio="manual")
        with open(self.manual_target, "w") as fh:
            json.dump({"targets": [fp]}, fh, indent=1, default=str)
        self.df_mode = "manual"
        if self.running("df"):
            self.stop("df")
        return self.start("df")

    def cal_path(self):
        return os.path.join(self.field, "df_cal.json")

    def cal_key(self):
        """(calibration key, per-burst key) of what DF is pointed at now: the cable/receiver phase offset depends
        on frequency, so each Wi-Fi channel / LTE EARFCN keeps its own zero."""
        if self.df_mode == "wifi" and self.wifi_target:
            w = self.wifi_target
            return "wifi:%s:%s" % (w["band"], w["channel"]), w["mac"]
        if self.df_mode == "freq" and self.freq_target:
            f = self.freq_target
            if f.get("id") is not None:
                t = _CAL_TECH[f["tech"]]
                return "%s:%s" % (t, f["chan"]), "%s:%s:%s" % (t, f["chan"], f["id"])
            return "%s:%s" % (_CAL_TECH[f["tech"]], f["chan"]), freq_label(f)
        try:
            import core.df_target as df_target
            fp, _ = df_target.read_target(self.df_target_path())
        except Exception:
            fp = None
        if fp and fp.get("earfcn") is not None and fp.get("pci") is not None:
            return "lte:%s" % fp["earfcn"], "lte:%s:%s" % (fp["earfcn"], fp["pci"])
        return None, None

    def cal_table(self):
        try:
            with open(self.cal_path()) as f:
                return json.load(f) or {}
        except (OSError, ValueError):
            return {}

    def df_zero(self, action):
        """'zero': the array is pointing straight at the target now (it is at 0 deg), so whatever phase the last
        ~10 s of its bursts show is the setup's own offset - save it for this frequency and restart DF with it.
        'clear': forget this frequency's offset."""
        key, bkey = self.cal_key()
        if not key:
            return "point DF at a cell or Wi-Fi device first"
        tab = self.cal_table()
        if action == "clear":
            tab.pop(key, None)
            msg = "zero offset cleared for %s" % key
        else:
            if self.df_mode == "freq" and bkey.count(":") < 2:
                rows = _freq_rows(os.path.join(self.field, "df.csv"), bkey, self.t0)
            else:
                rows = _wifi_bursts(os.path.join(self.field, "df_bursts.csv"), bkey, self.t0, n=2000)
            # only bursts measured with the CURRENT offset: anything from before the last zero (DF restarts then)
            # still carries the old residual, so a second press would apply the same correction twice
            last = DB._epoch((tab.get(key) or {}).get("utc") or "") or 0
            rows = [r for r in rows if (DB._epoch(r["t_full"]) or 0) > last + 2]
            if rows:
                newest = DB._epoch(rows[0]["t_full"]) or 0
                rows = [r for r in rows if (DB._epoch(r["t_full"]) or 0) >= newest - 10]
            strong = [r for r in rows if "strong" in r["frame"]]
            use = [r for r in (strong or rows) if r.get("dphi") not in ("", None)]
            if len(use) < 10:
                return "need at least 10 readings from the target in the last 10 s to zero (have %d) - let DF run" % len(use)
            ph = [float(r["dphi"]) for r in use]
            mean = math.atan2(sum(math.sin(p) for p in ph), sum(math.cos(p) for p in ph))
            old = float((tab.get(key) or {}).get("cal_phase") or 0.0)
            new = (old + mean + math.pi) % (2 * math.pi) - math.pi
            tab[key] = {"cal_phase": round(new, 4), "utc": C.utc_iso(), "bursts": len(use),
                        "spacing": self.spacing, "was_deg": _med([float(r["bearing"]) for r in use if r["bearing"]])}
            msg = "zeroed %s: offset %+.3f rad from %d bursts (it read %s deg)" % (
                key, new, len(use), tab[key]["was_deg"])
        tmp = self.cal_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(tab, f, indent=1)
        os.replace(tmp, self.cal_path())
        if self.running("df"):
            self.stop("df")
            self.start("df", opts=self.df_opts)
        return msg

    def set_wifi_target(self, b):
        """Point DF at one Wi-Fi device (MAC-gated): validate, switch DF to Wi-Fi mode and (re)start it."""
        mac = str(b.get("mac") or "").strip().lower().replace("-", ":")
        if not re.match(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$", mac):
            return "need a MAC like aa:bb:cc:dd:ee:ff (got %r)" % (b.get("mac") or "")
        band = str(b.get("band") or "").strip()
        band = "2.4" if band.startswith("2") else ("6" if band.startswith("6") else ("5" if band else ""))
        try:
            ch = int(str(b.get("channel") or "").strip())
        except ValueError:
            return "need a Wi-Fi channel number (e.g. 6 or 36)"
        if not band:
            band = "2.4" if ch <= 14 else "5"
        self.wifi_target = {"mac": mac, "channel": ch, "band": band, "ssid": str(b.get("ssid") or "")[:64],
                            "stream": b.get("stream", True) is not False,
                            "workers": max(1, min(8, int(b.get("workers") or 4)))}
        # the scan's standards column ("g/n/ax", "b/g/n" ...): no 802.11b -> 2.4 GHz DF can skip the 802.11b work
        std = str(b.get("std") or "") or _scanned_std(self.field, mac)    # typed MAC: look it up in the scan
        self.wifi_target["std"] = std[:40]
        self.wifi_target["ofdm_only"] = bool(band == "2.4" and std and not re.search(r"(^|[/\s])b([/\s]|$)", std))
        self.df_mode = "wifi"
        if self.running("df"):
            self.stop("df")
        return self.start("df", opts={"average": b.get("average")})

    def set_freq_target(self, b):
        """Point DF at a 2G cell (ARFCN, BSIC), a 3G cell (UARFCN, PSC) or a 5G cell (NR-ARFCN, PCI)."""
        tech = str(b.get("tech") or "").upper()
        try:
            chan = int(b.get("chan"))
        except (TypeError, ValueError):
            return "need a channel number"
        if tech not in ("GSM", "NR", "UMTS"):
            return "unknown technology %r" % tech
        self.freq_target = {"tech": tech, "chan": chan, "id": b.get("id"), "operator": b.get("operator") or "",
                            "cell_id": b.get("cell_id")}
        self.df_mode = "freq"
        if self.running("df"):
            self.stop("df")
        return self.start("df")

    def set_auto(self):
        self.df_mode = "auto"
        if self.running("df"):
            self.stop("df")
            return self.start("df")
        return "DF idle (auto); start it to follow the modem's pick"

    def stop_all(self):
        """Stop every tool at once (Ctrl-C to all, then TERM / KILL whatever is left after ~8 s)."""
        with self.lock:
            procs = [i["proc"] for i in self.procs.values()]
        for sig, wait in ((signal.SIGINT, 80), (signal.SIGTERM, 20), (signal.SIGKILL, 20)):
            left = [p for p in procs if p.poll() is None]
            if not left:
                break
            for p in left:
                try:
                    os.killpg(os.getpgid(p.pid), sig)
                except (OSError, ProcessLookupError):
                    pass
            for _ in range(wait):
                if all(p.poll() is not None for p in left):
                    break
                time.sleep(0.1)
        for name in list(self.procs):
            self.stop(name)



def kill_leftovers():
    """Tools a previous dashboard started and never stopped (it was killed without Ctrl-C): they keep the modems
    and the blade busy and write into the same logs. A dashboard tool is a session leader (start_new_session)
    running a script from this folder whose parent is gone (adopted by init) - a tool you started yourself in a
    terminal is not, so it is left alone. Returns what was stopped."""
    me, found = os.getpid(), []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        pid = int(pid)
        try:
            stat = open("/proc/%d/stat" % pid).read()
            fields = stat[stat.rindex(")") + 2:].split()
            ppid, sid = int(fields[1]), int(fields[3])
            cwd = os.path.realpath("/proc/%d/cwd" % pid)
            cmd = open("/proc/%d/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(errors="replace")
        except (OSError, ValueError, IndexError):
            continue
        if sid != pid or cwd != os.path.realpath(HERE) or ".py" not in cmd or "dashboard/server.py" in cmd \
                or "webdash.py" in cmd:
            continue
        try:
            pcomm = open("/proc/%d/comm" % ppid).read().strip() if ppid > 1 else "init"
        except OSError:
            pcomm = "?"
        if ppid != 1 and pcomm not in ("systemd", "init", "?"):
            continue
        found.append((pid, cmd.strip()[:90]))
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGKILL):
        alive = []
        for pid, _ in found:
            try:
                os.killpg(pid, sig)
                alive.append(pid)
            except (OSError, ProcessLookupError):
                pass
        if not alive:
            break
        for _ in range(40):
            if not any(os.path.exists("/proc/%d" % p) and "zombie" not in _state(p) for p in alive):
                break
            time.sleep(0.1)
    return found



def _state(pid):
    try:
        return open("/proc/%d/status" % pid).read().split("State:")[1].split("\n")[0].lower()
    except (OSError, IndexError):
        return "zombie"

    def clear_log(self, name=None):
        """Truncate one tool's output log (or all of them) so the live-output pane starts fresh. A running tool
        keeps writing to the same file, so new lines appear again straight away."""
        names = [name] if name else ([t["k"] for t in TOOLS] + ["df"] + W.extra_jobs())
        for n in names:
            p = os.path.join(self.logdir, "%s.log" % n)
            try:
                open(p, "wb").close()
            except OSError:
                pass
        return "cleared %s" % (name or "all output")

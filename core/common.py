"""Shared helpers for the GSM and LTE tools: colours, result tables, operator names, timestamps.

Colour is used when writing to a terminal or a `tee` pipe; set the environment variable NO_COLOR=1
(or pass --no-color to a tool) to turn it off.
"""
import os
import re
import sys
import time
from datetime import datetime, timezone

# ------------------------------------------------------------------------------------------- colours
_ANSI = {"red": "31", "green": "32", "yellow": "33", "blue": "34", "magenta": "35", "cyan": "36",
         "grey": "90", "bold": "1"}
_USE_COLOUR = [os.environ.get("NO_COLOR") is None]


def set_colour(enabled):
    _USE_COLOUR[0] = bool(enabled)


def colour_on():
    return _USE_COLOUR[0]


def c(text, colour):
    """Wrap text in an ANSI colour (or return it unchanged when colour is off)."""
    if not _USE_COLOUR[0] or not colour:
        return str(text)
    codes = ";".join(_ANSI[p] for p in colour.split("+") if p in _ANSI)
    return "\x1b[%sm%s\x1b[0m" % (codes, text)


def strip(text):
    return re.sub("\x1b\\[[0-9;]*m", "", str(text))


_STATUS = [False]
_LAST_LINE = [None]


def status(text):
    """Show a one-line progress message that the next printed line replaces (terminal only). With
    STATUS_LINES=1 in the environment (output going to another program, e.g. tools/sync_check.py) each message is
    printed as an ordinary line instead, so the progress can still be followed."""
    if os.environ.get("STATUS_LINES") == "1" and not sys.stdout.isatty():
        if text != _LAST_LINE[0]:
            _LAST_LINE[0] = text
            print(c(text.strip(), "grey"), flush=True)
        return
    if sys.stdout.isatty():
        # never wider than the terminal: a wrapped line cannot be cleared and the next line would overlap it
        import shutil
        width = max(20, shutil.get_terminal_size((100, 24)).columns - 1)
        if len(text) > width:
            text = text[:width - 3] + "..."
        sys.stdout.write("\r\x1b[K" + c(text, "grey"))
        sys.stdout.flush()
        _STATUS[0] = True


def clear_status():
    """Remove the progress line shown by status()."""
    if _STATUS[0]:
        sys.stdout.write("\r\x1b[K")
        sys.stdout.flush()
        _STATUS[0] = False


def heading(title):
    """Section heading line."""
    clear_status()
    print("", flush=True)
    print(c("== %s " % title + "=" * max(0, 70 - len(title)), "cyan+bold"), flush=True)


def info(text):
    clear_status()
    print(c(text, "grey"), flush=True)


def warn(text):
    clear_status()
    print(c(text, "yellow"), flush=True)


# --------------------------------------------------------------------------------------------- tables
class Table(object):
    """Fixed-width text table with optional per-cell colour.

        t = Table(["ARFCN", "Cell ID", "Operator"])
        t.add([13, 942, ("Vodafone", "red")])     # a cell can be a value or (value, colour)
        t.show()
    """

    def __init__(self, columns, align=None):
        self.columns = list(columns)
        self.align = align or {}
        self.rows = []

    def add(self, cells, colour=None):
        """Add a row. colour (optional) is applied to every cell without its own colour."""
        row = []
        for cell in cells:
            if isinstance(cell, tuple):
                row.append((str(cell[0]), cell[1]))
            else:
                row.append(("" if cell is None else str(cell), colour))
        self.rows.append(row)

    def show(self, title=None):
        if title:
            heading(title)
        if not self.rows:
            print(c("  (nothing to show)", "grey"), flush=True)
            return
        widths = [len(h) for h in self.columns]
        for row in self.rows:
            for i, (val, _col) in enumerate(row):
                widths[i] = max(widths[i], len(val))

        def fmt(i, val):
            return val.rjust(widths[i]) if self.align.get(self.columns[i]) == "right" else val.ljust(widths[i])
        line = "+" + "+".join("-" * (w + 2) for w in widths) + "+"
        print(c(line, "grey"), flush=True)
        print(c("|", "grey") + c("|", "grey").join(" " + c(fmt(i, h), "bold") + " "
                                                   for i, h in enumerate(self.columns)) + c("|", "grey"), flush=True)
        print(c(line, "grey"), flush=True)
        for row in self.rows:
            print(c("|", "grey") + c("|", "grey").join(" " + c(fmt(i, val), col) + " "
                                                       for i, (val, col) in enumerate(row)) + c("|", "grey"),
                  flush=True)
        print(c(line, "grey"), flush=True)


# -------------------------------------------------------------------------------------------- networks
OPERATORS = {
    (234, 10): "O2", (234, 15): "Vodafone", (234, 20): "Three", (234, 30): "EE", (234, 31): "EE",
    (234, 32): "EE", (234, 33): "EE", (234, 50): "JT", (234, 55): "Sure", (234, 58): "Manx Telecom",
}
OPERATOR_COLOUR = {"Vodafone": "red", "O2": "blue", "EE": "cyan", "Three": "magenta"}


def operator(mcc, mnc):
    try:
        return OPERATORS.get((int(mcc), int(mnc)), "")
    except (TypeError, ValueError):
        return ""


def op_cell(name):
    """Table cell for an operator name, coloured per network."""
    return (name or "unknown", OPERATOR_COLOUR.get(name, ""))


# -------------------------------------------------------------------------------------------- utilities
def user_home():
    """The real user's home, even under sudo - so tools run with sudo (the radio needs it) and tools run without
    it (the dashboard) agree on the same ~/field, instead of splitting between /root/field and /home/<user>/field."""
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        import pwd
        try:
            return pwd.getpwnam(user).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


def field_dir():
    """The ~/field folder the tools share (resolved to the real user even under sudo)."""
    return os.path.join(user_home(), "field")


def now_stamp():
    t = datetime.now(timezone.utc)
    return t.strftime("%H:%M:%S.") + "%03d" % (t.microsecond // 1000)


def utc_iso(t=None):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t if t is not None else time.time()))


class quiet(object):
    """Context manager that hides console output from C/C++ libraries (radio drivers print a lot).
    Ctrl-C is held back while output is redirected, so the terminal can never be left silenced."""

    def __enter__(self):
        import signal
        try:
            signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT})
            self._masked = True
        except (AttributeError, ValueError):
            self._masked = False
        sys.stdout.flush()
        sys.stderr.flush()
        self._null = [os.open(os.devnull, os.O_RDWR) for _ in range(2)]
        self._save = (os.dup(1), os.dup(2))
        os.dup2(self._null[0], 1)
        os.dup2(self._null[1], 2)
        return self

    def __exit__(self, *exc):
        import signal
        sys.stdout.flush()
        sys.stderr.flush()
        os.dup2(self._save[0], 1)
        os.dup2(self._save[1], 2)
        for fd in list(self._null) + list(self._save):
            os.close(fd)
        if self._masked:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT})
        return False


def stop_on_first_ctrl_c():
    """First Ctrl-C stops the tool cleanly; further Ctrl-C (e.g. forwarded by `timeout`) are ignored so the
    summary is always printed."""
    import signal

    def handler(signum, frame):
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, handler)


def ignore_ctrl_c():
    import signal
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    except (KeyboardInterrupt, ValueError):
        pass


def stop_leftovers(script_names=(), program_names=()):
    """Stop processes left from earlier runs: python scripts with one of script_names in their command line, and
    programs named in program_names (e.g. srsRAN's pdsch_ue left running after its tool was killed - they keep
    the CPU at 100% and slow every new run down). This process and its parents are never touched.
    Returns the number stopped."""
    import signal
    keep, pid = set(), os.getpid()
    while pid > 1:                                   # this process and its ancestors
        keep.add(pid)
        try:
            pid = int(open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
    found = []
    for name in os.listdir("/proc"):
        if not name.isdigit() or int(name) in keep:
            continue
        try:
            cmd = open("/proc/%s/cmdline" % name, "rb").read().replace(b"\x00", b" ").decode(errors="replace")
        except OSError:
            continue
        if not cmd:
            continue
        exe = os.path.basename(cmd.split()[0])
        if exe in program_names or ("python" in exe and any(t in cmd for t in script_names)):
            found.append(int(name))
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for p in found:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        if found and sig == signal.SIGTERM:
            time.sleep(1.0)
    return len(found)


# Heavy processing leaves one CPU core free and runs at lower priority, so the Pi (and an SSH session to it)
# stays responsive while a tool is working.
WORKERS = max(1, (os.cpu_count() or 4) - 1)


def be_nice():
    """Lower this tool's priority (srsRAN and other child programs inherit it)."""
    try:
        os.nice(10)
    except (AttributeError, OSError):
        pass


def rate_colour(pct):
    return "green" if pct >= 95 else ("yellow" if pct >= 70 else "red")


# ------------------------------------------------------------------------------------- which BladeRF
def blade_serial():
    """The BladeRF this program should use, by serial number (env FBS_BLADE, set per tool by the dashboard when
    several blades are plugged in: one for decoding, others for direction finding). None = the first one."""
    s = (os.environ.get("FBS_BLADE") or "").strip()
    return s or None


def blade_devstr():
    """libbladeRF device identifier for blade_serial() ("*:serial=..."), or None for the first blade."""
    s = blade_serial()
    return ("*:serial=%s" % s) if s else None


def list_blades():
    """Plugged-in BladeRFs from sysfs (no device is opened): [{"serial", "usb", "speed_mbps"}]."""
    import glob
    out = []
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        try:
            if open(os.path.join(d, "idVendor")).read().strip().lower() != "2cf0":
                continue
        except OSError:
            continue
        def rd(name):
            try:
                return open(os.path.join(d, name)).read().strip()
            except OSError:
                return ""
        sp = rd("speed")
        out.append({"serial": rd("serial"), "usb": os.path.basename(d), "speed_mbps": int(sp) if sp.isdigit() else None,
                    "product": rd("product")})
    return out


def cpu_temp():
    """CPU temperature in °C from Linux's sensors (AMD k10temp / Intel coretemp / Raspberry Pi), or None."""
    import glob
    for d in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            name = open(os.path.join(d, "name")).read().strip()
            if name in ("k10temp", "coretemp", "zenpower", "cpu_thermal", "x86_pkg_temp"):
                return int(open(os.path.join(d, "temp1_input")).read()) / 1000.0
        except (OSError, ValueError):
            continue
    try:
        return int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0
    except (OSError, ValueError):
        return None


#!/usr/bin/env python3
"""Reference cell scan with the Teltonika CALYX (ALA440 module): every LTE/3G/GSM cell the modem hears, with its
EARFCN, PCI, TAC and Cell ID - then a comparison with what the SDR decoder has decoded.

  sudo python3 modems/calyx_scan.py                    # scan LTE, all bands (can take a few minutes)
  sudo python3 modems/calyx_scan.py --band 20 3        # only band 20 (800) and band 3 (1800) - faster
  sudo python3 modems/calyx_scan.py --rat all          # LTE + GSM + 3G (whatever the modem's firmware lists)
  sudo python3 modems/calyx_scan.py --rat umts         # 3G (UMTS / WCDMA) only: UARFCN, PSC, LAC, Cell ID
  sudo python3 modems/calyx_scan.py --earfcn 6300 76 --loop   # only these carriers, scanned again and again
  sudo python3 modems/calyx_scan.py --loop             # repeat, adding new cells to the list
  sudo python3 modems/calyx_scan.py --sdr              # then decode the same cells with the SDR and compare
  sudo python3 modems/calyx_scan.py --loop --pick      # loop, and hand the strongest cell to df/blade.py --watch-target

Uses the ALA440's AT^NETSCAN command (manual section 8.15). It works without a SIM and lists the cells of all
operators, like a phone's network-monitor scan, but each line is decoded by the modem from the cell itself.

The scan lists the best cell per operator per frequency; the modem's neighbour list (AT^CELLINFO=2) adds the other
PCIs it measures (without Cell IDs). The table shows for each cell whether the SDR has decoded it (from ~/field/lte_cells.csv, written by lte/decode.py
and lte/track.py) and whether the Cell IDs agree. At the end it prints the lte/decode.py command to look for the
cells the SDR has not decoded yet. Results are added to ~/field/modem_cells.csv; the modem's raw answers are kept
in ~/field/modem_scan_raw.txt (send that file if the table looks wrong).

Before the first run after a reboot the serial ports need the driver:
  sudo modprobe option && echo 1d12 0101 | sudo tee /sys/bus/usb-serial/drivers/option1/new_id
"""
import argparse
import calendar
import csv
import glob
import os
import re
import select
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 modems/calyx_scan.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
from modems.probe import open_port, command          # noqa: E402
import modems.plan as MP                                  # noqa: E402

RAT = {"gsm": 0, "umts": 1, "lte": 2, "all": 3}
LTE_RE = re.compile(r'"?4G"?\s*,\s*Freq:\s*(\d+)\s*,\s*RSRP:\s*(-?\d+)\s*,\s*RSRQ:\s*(-?\d+)\s*,\s*PCI:\s*(\d+)\s*,'
                    r'\s*TAC:\s*(\w+)\s*,\s*CellID:\s*(\w+)(?:\s*,\s*cellBar:\s*(\d+))?', re.I)
GSM_RE = re.compile(r'"?2G"?\s*,\s*Freq:\s*(\d+)\s*,\s*RSSI:\s*(-?\d+)\s*,\s*bsic:\s*(\d+)\s*,\s*LAC:\s*(\w+)'
                    r'.*?CellID:\s*(\w+)(?:\s*,\s*cellBar:\s*(\d+))?', re.I)
UMTS_RE = re.compile(r'"?(?:3G|WCDMA|UMTS)"?\s*,\s*(Freq:.*)', re.I)
KV_RE = re.compile(r'([A-Za-z_]+)\s*:\s*(-?[0-9A-Fa-fx.]+)')
OP_RE = re.compile(r'\^NETSCAN:\s*"([^"]*)"\s*,\s*"([^"]*)"\s*,\s*"([^"]*)"')

def user_home():
    """The real user's home even under sudo (the SDR tools write to /home/<user>/field, not /root/field)."""
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        import pwd
        try:
            return pwd.getpwnam(user).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


FIELD = os.path.join(user_home(), "field")
# LTE bands by downlink EARFCN range (the scan can be limited to a band, not to one EARFCN)
LTE_BANDS = [(1, 0, 599), (3, 1200, 1949), (7, 2750, 3449), (8, 3450, 3799), (20, 6150, 6449), (28, 9210, 9659),
             (32, 9920, 10359), (38, 37750, 38249), (40, 38650, 39649)]


def band_of(earfcn):
    return next((b for b, lo, hi in LTE_BANDS if lo <= earfcn <= hi), None)


SDR_CSV = os.path.join(FIELD, "lte_cells.csv")
OUT_CSV = os.path.join(FIELD, "modem_cells.csv")
RAW = os.path.join(FIELD, "modem_scan_raw.txt")
NEIGH_RE = re.compile(r'"(intra|inter)"\s*,\s*"LTE"\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)')


def give_back(path):
    """Files written under sudo: hand them to the real user so the SDR tools can still write to them."""
    user = os.environ.get("SUDO_USER")
    if user and user != "root" and os.path.exists(path):
        import pwd
        try:
            pw = pwd.getpwnam(user)
            os.chown(path, pw.pw_uid, pw.pw_gid)
        except (KeyError, OSError):
            pass


def neighbours(fd):
    """AT^CELLINFO=2: the cells the modem measures around the one it camps on -> [{freq, pci, rsrp, rsrq}].
    No Cell ID here, but it lists PCIs the scan does not (the scan shows only the best cell per operator)."""
    text = command(fd, "AT^CELLINFO=2", 5)
    with open(RAW, "a") as fh:
        fh.write("=== %s AT^CELLINFO=2\n%s\n" % (C.utc_iso(), text.strip()))
    out = []
    for m in NEIGH_RE.finditer(text):
        pci = int(m.group(3))
        if pci <= 503:                                # 65535 = no cell
            out.append({"freq": int(m.group(2)), "pci": pci, "rsrq": float(m.group(4)),
                        "rsrp": float(m.group(5))})
    return out


def num(text):
    text = text.strip()
    try:
        return int(text)
    except ValueError:
        return int(text, 16)                         # some firmwares print TAC / Cell ID in hex


def load_driver():
    """The CALYX's serial ports need the 'option' driver told about it (once per boot, and again whenever the
    dongle drops off the USB and re-appears). Needs root. Returns True if it could try (i.e. we are root)."""
    if os.geteuid() != 0:
        return False
    import subprocess
    subprocess.run(["modprobe", "option"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        with open("/sys/bus/usb-serial/drivers/option1/new_id", "w") as fh:
            fh.write("1d12 0101\n")
    except OSError:
        pass                                         # already known to the driver, or not bound yet - that's fine
    return True


_CLAIM = {}                                          # usb device -> open lock file, held while this program runs


def usb_device(port):
    """The physical USB device a serial port belongs to (e.g. '3-4.1'), from sysfs - every AT port of one modem
    maps to the same device. Falls back to the port name."""
    try:
        path = os.path.realpath("/sys/class/tty/%s/device" % os.path.basename(port))
    except OSError:
        return os.path.basename(port)
    devs = [part for part in path.split("/") if re.match(r"^\d+-[\d.]+$", part)]
    return devs[-1] if devs else os.path.basename(port)


def claim(port):
    """Lock this port's modem for this program (non-blocking). False if another scan already holds that modem -
    then we must not even send it a command, or we would steal the replies of the scan that is using it."""
    import fcntl
    dev = usb_device(port)
    if dev in _CLAIM:
        return True
    try:
        fh = open(os.path.join("/tmp", "fbs_modem_%s.lock" % dev), "a")
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    _CLAIM[dev] = fh
    return True


def release(port):
    fh = _CLAIM.pop(usb_device(port), None)
    if fh:
        fh.close()


def usb_vendor(port):
    """USB vendor ID of a serial port from sysfs ('2c7c' = Quectel, '1d12' = CALYX), None if unknown."""
    try:
        d = os.path.realpath("/sys/class/tty/%s/device" % os.path.basename(port))
    except OSError:
        return None
    for _ in range(6):
        f = os.path.join(d, "idVendor")
        if os.path.exists(f):
            try:
                return open(f).read().strip().lower()
            except OSError:
                return None
        d = os.path.dirname(d)
    return None


def _probe_ports(imei=None):
    """The AT port of a CALYX (ALA440 - the modem whose AT^NETSCAN this scan uses), or None. With several modems
    on the USB (a second CALYX, the Quectel 5G one) only an ALA440 is taken - the Quectel answers AT too but has
    no AT^NETSCAN. imei (or its last digits, or env FBS_MODEM_IMEI) picks one CALYX when there are two."""
    imei = imei or os.environ.get("FBS_MODEM_IMEI") or None
    usb = os.environ.get("FBS_MODEM_USB") or None    # one physical CALYX by its USB position (e.g. 3-4), from --usb
    ports = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"),
                   key=lambda p: (len(p), p))         # ttyUSB2 before ttyUSB10
    for p in ports:
        if usb_vendor(p) == "2c7c":
            continue                                 # the Quectel 5G modem: never touch it (the 5G scan owns it)
        if usb and usb_device(p) != usb:
            continue                                 # another CALYX: this scan is bound to the one at `usb`
        if not claim(p):
            continue                                 # another scan is using this modem: leave it alone
        found = False
        try:
            fd = open_port(p)
        except OSError:
            release(p)
            continue
        try:
            if "OK" in command(fd, "AT", 1.5):
                ident = command(fd, "ATI", 2.0)
                # only a CALYX (another modem, e.g. the Quectel RG255C, has no AT^NETSCAN), and the asked-for one
                found = "ALA440" in ident and not (imei and str(imei) not in ident)
        finally:
            os.close(fd)
        if found:
            return p                                 # keep the claim: this modem is ours until we exit
        release(p)
    return None


def find_port(given, imei=None):
    if given:
        return given
    if imei:
        os.environ["FBS_MODEM_IMEI"] = str(imei)
    port = _probe_ports()
    if port:
        return port
    # no port yet: bind the driver (root only) and then POLL - the ttyUSB ports can take several seconds to
    # appear after new_id on a first bind, so a single quick look used to give up too early
    if load_driver():
        C.info("no modem port yet - loaded the modem's serial driver, waiting for it to come up...")
        for _ in range(15):                          # up to ~15 s
            time.sleep(1)
            port = _probe_ports()
            if port:
                C.info("modem port is up: %s" % port)
                return port
    hint = "" if os.geteuid() == 0 else "\nRun the dashboard/scan with sudo so it can load the modem driver."
    if os.environ.get("FBS_MODEM_IMEI"):
        hint += "\n(only looking for the CALYX with IMEI ...%s - FBS_MODEM_IMEI)" % os.environ["FBS_MODEM_IMEI"]
    if any(os.path.exists(f) for f in glob.glob("/tmp/fbs_modem_*.lock")):
        hint += ("\nIf both CALYX modems are already in use by other scans (e.g. the 2G and 4G modem scans), stop "
                 "one of them first.")
    sys.exit("No modem AT port found. Is the CALYX plugged in (USB)? Check with: lsusb | grep -i 1d12\n"
             "Load the driver by hand: sudo modprobe option && echo 1d12 0101 | "
             "sudo tee /sys/bus/usb-serial/drivers/option1/new_id" + hint)


def scan(fd, rat, band, timeout, quiet=False):
    """Send AT^NETSCAN, show progress while the modem searches, return its answer lines."""
    cmd = "AT^NETSCAN=%d" % rat + (",%d" % band if band else "")
    os.write(fd, (cmd + "\r").encode())
    buf, t0 = b"", time.time()
    while time.time() - t0 < timeout:
        if not quiet:
            C.status("  %s: modem scanning... %.0f s" % (cmd, time.time() - t0))
        r, _, _ = select.select([fd], [], [], 1.0)
        if not r:
            continue
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            continue
        if not chunk:                                # readable but empty = the port hung up (modem reset / unplugged)
            raise OSError("the modem's port closed (it reset or dropped off the USB)")
        buf += chunk
        text = buf.decode(errors="replace")
        if re.search(r"\r\n(OK|ERROR|\+CME ERROR:[^\r]*)\r\n", text):
            break
    if not quiet:
        C.clear_status()
    text = buf.decode(errors="replace")
    with open(RAW, "a") as fh:
        fh.write("=== %s %s (%.0f s)\n%s\n" % (C.utc_iso(), cmd, time.time() - t0, text.strip()))
    if "OK" not in text and not quiet:
        err = re.search(r"(\+CME ERROR:[^\r\n]*|ERROR)", text)
        C.warn("  %s -> %s" % (cmd, err.group(1) if err else "no answer in %d s" % timeout))
    return text.splitlines()


def _unstick(fd, n):
    """A scan got no answer before the timeout: stop it and restart the modem's radio (AT+CFUN=0 then 1) so the
    next scan starts clean, instead of waiting on a modem that has hung."""
    C.warn("  the modem did not finish the scan - restarting its radio (%d in a row)" % n)
    command(fd, "AT", 3)                                 # any character aborts a running AT command
    command(fd, "AT+CFUN=0", 15)
    time.sleep(2)
    command(fd, "AT+CFUN=1", 15)
    time.sleep(3)
    command(fd, "ATE0", 2)


def usb_rebind(usb):
    """Soft unplug / replug of one USB device (root): what pulling the cable out and in again does, without
    touching it. Used when a modem is on the USB but has stopped answering."""
    path = "/sys/bus/usb/devices/%s/authorized" % usb
    if not usb or os.geteuid() != 0 or not os.path.exists(path):
        return False
    try:
        with open(path, "w") as fh:
            fh.write("0")
        time.sleep(2)
        with open(path, "w") as fh:
            fh.write("1")
    except OSError:
        return False
    C.warn("  re-plugged the modem at USB %s in software (it was not answering)" % usb)
    return True


def _usb_state(usb):
    """One line on what the USB socket shows: nothing / the modem without serial ports / ports that do not answer."""
    if not usb:
        return "looking on every USB socket"
    d = "/sys/bus/usb/devices/%s" % usb
    if not os.path.exists(d):
        return "NOTHING on USB %s (unplugged, no power, or the modem is restarting)" % usb
    ttys = sorted({os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "ttyUSB*"))}, key=lambda p: (len(p), p))
    if not ttys and not glob.glob(os.path.join(d, usb + ":*")):
        return ("the modem is on USB %s but the Pi cannot set it up (USB error) - move it to another socket / cable"
                % usb)
    if not ttys:
        return "the modem is on USB %s but has no serial ports yet (still starting / driver)" % usb
    return "the modem is on USB %s (%s) but does not answer AT - if this lasts, unplug it for 10 s" % (
        usb, " ".join(ttys))


def wait_for_modem(args, why):
    """Wait - for as long as it takes - until this scan's modem answers again; -> (fd, port). Calyx modems take
    30-90 s to boot after a reset. Every few minutes a software re-plug of its USB socket and a driver reload.
    Never exits: the scan keeps going as soon as the modem is back (it used to give up after 60 s and stay off)."""
    usb = args.usb or os.environ.get("FBS_MODEM_USB") or ""
    C.warn("  %s - waiting for the modem to come back..." % why)
    t0, next_kick, last_note = time.time(), time.time() + 120, 0
    while True:
        time.sleep(5)
        p = (args.port if args.port and os.path.exists(args.port) else None) if args.port else _probe_ports(args.imei)
        if p:
            try:
                fd = open_port(p)
                command(fd, "ATE0", 2)
                C.info("modem is back on %s after %.0f s" % (p, time.time() - t0))
                return fd, p
            except OSError:
                pass
        waited = time.time() - t0
        if getattr(args, "usb_auto", False) and usb and waited > 60:
            # not bound to this socket by you: take any other free Calyx (the lock stops us taking one in use)
            os.environ.pop("FBS_MODEM_USB", None)
            p = _probe_ports(args.imei)
            if p:
                new = usb_device(p)
                C.warn("  nothing answers at USB %s - using the free Calyx at USB %s instead" % (usb, new))
                args.usb = new
                os.environ["FBS_MODEM_USB"] = new
                fd = open_port(p)
                command(fd, "ATE0", 2)
                return fd, p
            os.environ["FBS_MODEM_USB"] = usb
        if time.time() >= next_kick:
            load_driver()
            on_usb = bool(usb) and os.path.exists("/sys/bus/usb/devices/%s" % usb)
            if on_usb:
                usb_rebind(usb)
            else:
                C.warn("  no modem at USB %s at all after %.0f s - check its cable / power" % (usb or "?", waited))
            next_kick = time.time() + (300 if waited > 600 else 120)
        if time.time() - last_note > 30:
            last_note = time.time()
            C.status("  waiting for the modem: %.0f s - %s" % (waited, _usb_state(usb)))


def _reconnect(fd, port, args, err):
    """The modem's port went away mid-scan (a reset, or a USB drop - often power). Wait for it and carry on."""
    try:
        os.close(fd)
    except OSError:
        pass
    release(port)
    return wait_for_modem(args, err)


def umts_cell(text, plmn):
    """A 3G line's 'Key: value' pairs -> cell. Firmwares differ in names and order (RSCP or RSSI, PSC / SC /
    PSCode), so this takes them by name instead of position. None if there is no UARFCN or scrambling code."""
    kv = {k.lower(): v for k, v in KV_RE.findall(text)}

    def pick(*names):
        for n in names:
            if kv.get(n) not in (None, ""):
                try:
                    return num(kv[n])
                except ValueError:
                    try:
                        return int(float(kv[n]))
                    except ValueError:
                        return None
        return None
    freq, psc = pick("freq", "uarfcn"), pick("psc", "pscode", "sc", "scramblingcode", "primaryscramblingcode")
    if freq is None or psc is None:
        return None
    return {"rat": "UMTS", "freq": freq, "psc": psc, "level": pick("rscp", "rssi") or -999,
            "rsrq": pick("ecio", "ecno") if pick("ecio", "ecno") is not None else "",
            "tac": pick("lac") or 0, "cell_id": pick("cellid", "cid", "ci") or 0,
            "barred": kv.get("cellbar", ""), "plmn": plmn}


def parse(lines):
    """-> list of cells {rat, freq, pci/bsic, tac/lac, cell_id, level, plmn}."""
    cells, plmn = [], ""
    for line in lines:
        m = OP_RE.search(line)
        if m:
            plmn = m.group(3) or m.group(2)
            continue
        m = LTE_RE.search(line)
        if m:
            cid = num(m.group(6))
            cells.append({"rat": "LTE", "freq": int(m.group(1)), "level": int(m.group(2)), "rsrq": int(m.group(3)),
                          "pci": int(m.group(4)), "tac": num(m.group(5)), "cell_id": cid, "enb": cid >> 8,
                          "sector": cid & 255, "barred": m.group(7) or "", "plmn": plmn})
            continue
        m = UMTS_RE.search(line)
        if m:
            c = umts_cell(m.group(1), plmn)
            if c:
                cells.append(c)
            continue
        m = GSM_RE.search(line)
        if m:
            cells.append({"rat": "GSM", "freq": int(m.group(1)), "level": int(m.group(2)), "bsic": int(m.group(3)),
                          "tac": num(m.group(4)), "cell_id": num(m.group(5)), "barred": m.group(6) or "",
                          "plmn": plmn})
    return cells


START_EPOCH = time.time()                                # when this run started - older SDR decodes don't count


def _epoch(s):
    """An ISO 'YYYY-MM-DDTHH:MM:SS' UTC timestamp as a unix epoch, or None."""
    try:
        return calendar.timegm(time.strptime((s or "")[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, TypeError):
        return None


def sdr_results(since=START_EPOCH):
    """(earfcn, pci) -> set of Cell IDs the SDR decoded in THIS session, from lte_cells.csv. Rows older than
    `since` (by default when this program started) are ignored, so a decode left in the CSV by a PREVIOUS run is
    not reported as 'SDR decoded' - the modem only credits the SDR for a cell it decoded while this run is going."""
    out = {}
    if not os.path.exists(SDR_CSV):
        return out
    with open(SDR_CSV) as fh:
        for r in csv.DictReader(fh):
            try:
                key = (int(r["earfcn"]), int(r["pci"]))
            except (ValueError, KeyError, TypeError):
                continue
            if since is not None:
                e = _epoch(r.get("utc"))
                if e is None or e < since - 1:            # 1 s slack for clock granularity
                    continue
            out.setdefault(key, set())
            if r.get("cell_id"):
                out[key].add(int(r["cell_id"]))
    return out


def operator(plmn):
    plmn = re.sub(r"\D", "", plmn or "")
    if len(plmn) >= 5:
        return C.operator(plmn[:3], plmn[3:]) or plmn
    return plmn or "-"


def save(cells):
    os.makedirs(os.path.dirname(OUT_CSV), exist_ok=True)
    new = not os.path.exists(OUT_CSV)
    with open(OUT_CSV, "a") as fh:
        if new:
            fh.write("utc,rat,freq,pci_or_bsic,plmn,tac_or_lac,cell_id,enb,sector,level_dbm,rsrq,barred\n")
        for c in cells:
            fh.write("%s,%s,%d,%s,%s,%d,%d,%s,%s,%d,%s,%s\n" % (
                C.utc_iso(), c["rat"], c["freq"], c.get("pci", c.get("bsic", c.get("psc"))), c["plmn"], c["tac"], c["cell_id"],
                c.get("enb", ""), c.get("sector", ""), c["level"], c.get("rsrq", ""), c["barred"]))


def show(cells, sdr, neigh=()):
    lte = sorted((c for c in cells if c["rat"] == "LTE"), key=lambda c: (c["freq"], -c["level"]))
    todo = {}
    if lte:
        t = C.Table(["EARFCN", "PCI", "Operator", "TAC", "eNB", "Sector", "Cell ID", "RSRP", "RSRQ", "Seen", "SDR"],
                    align={k: "right" for k in ("EARFCN", "PCI", "TAC", "eNB", "Sector", "Cell ID", "RSRP", "RSRQ")})
        ok = 0
        for c in lte:
            got = sdr.get((c["freq"], c["pci"]))
            if got and c["cell_id"] in got:
                ok += 1
                mark = ("decoded, same Cell ID", "green")
            elif got:
                mark = ("decoded, other ID %s" % ",".join(map(str, sorted(got))), "yellow")
            elif got is not None:
                mark = ("seen, not decoded", "yellow")
            else:
                mark = ("not decoded", "red")
            if not (got and c["cell_id"] in got):
                todo.setdefault(c["freq"], []).append(c["pci"])
            t.add([c["freq"], c["pci"], C.op_cell(operator(c["plmn"])), c["tac"], c["enb"], c["sector"],
                   (c["cell_id"], "green+bold"), c["level"], c["rsrq"], seen_text(c), mark])
        t.show("LTE cells the modem decoded: %d   (SDR has decoded %d of them)" % (len(lte), ok))
    known = {(c["freq"], c["pci"]) for c in lte}
    extra = sorted({(n["freq"], n["pci"]): n for n in neigh if (n["freq"], n["pci"]) not in known}.values(),
                   key=lambda n: (n["freq"], -n["rsrp"]))
    if extra:
        t = C.Table(["EARFCN", "PCI", "RSRP", "RSRQ", "SDR"], align={k: "right" for k in ("EARFCN", "PCI", "RSRP",
                                                                                         "RSRQ")})
        for n in extra:
            got = sdr.get((n["freq"], n["pci"]))
            if got:
                mark = ("decoded, Cell ID %s" % ",".join(map(str, sorted(got))), "green")
            else:
                mark = ("seen, not decoded" if got is not None else "not decoded", "red")
                todo.setdefault(n["freq"], []).append(n["pci"])
            t.add([n["freq"], n["pci"], "%g" % n["rsrp"], "%g" % n["rsrq"], mark])
        t.show("More cells the modem measures (neighbour list, the modem gives no Cell ID for these): %d"
               % len(extra))
    gsm = sorted((c for c in cells if c["rat"] == "GSM"), key=lambda c: (c["freq"], -c["level"]))
    if gsm:
        t = C.Table(["ARFCN", "BSIC", "Operator", "LAC", "Cell ID", "RSSI"],
                    align={k: "right" for k in ("ARFCN", "BSIC", "LAC", "Cell ID", "RSSI")})
        for c in gsm:
            t.add([c["freq"], c["bsic"], C.op_cell(operator(c["plmn"])), c["tac"], (c["cell_id"], "green+bold"),
                   c["level"]])
        t.show("GSM cells the modem decoded: %d" % len(gsm))
    umts = sorted((c for c in cells if c["rat"] == "UMTS"), key=lambda c: (c["freq"], -c["level"]))
    if umts:
        t = C.Table(["UARFCN", "PSC", "Operator", "LAC", "Cell ID", "RSCP", "Ec/Io"],
                    align={k: "right" for k in ("UARFCN", "PSC", "LAC", "Cell ID", "RSCP", "Ec/Io")})
        for c in umts:
            t.add([c["freq"], c["psc"], C.op_cell(operator(c["plmn"])), c["tac"], (c["cell_id"], "green+bold"),
                   c["level"], c["rsrq"]])
        t.show("3G cells the modem decoded: %d" % len(umts))
    if todo:
        earfcns = sorted(todo)
        pairs = ["%d:%d" % (f, p) for f in earfcns for p in sorted(set(todo[f]))]
        C.info("Cells the SDR has not decoded yet: %s - run the SDR on their EARFCN(s):" % ", ".join(pairs))
        print("  LD_LIBRARY_PATH=/usr/local/lib python3 lte/decode.py --earfcn %s --dual --loop" %
              " ".join(map(str, earfcns)), flush=True)
    return todo


def seen_text(c):
    """First and last time (Pi clock) the modem reported the cell, and in how many scans."""
    if "first" not in c:
        return "-"
    if c.get("times", 1) <= 1:
        return time.strftime("%H:%M:%S", time.localtime(c["first"]))
    return "%s-%s (%dx)" % (time.strftime("%H:%M:%S", time.localtime(c["first"])),
                            time.strftime("%H:%M:%S", time.localtime(c["last"])), c["times"])


def cells_arg(todo):
    return ["--cells"] + ["%d:%s" % (f, ",".join(map(str, sorted(set(p))))) for f, p in sorted(todo.items())]


def pick_target(seen, args, state):
    """Choose ONE LTE cell to hand to the direction-finding SDR and write it to the handover file. The modem
    finds every cell fast; this picks which one the SDR should point at. By default the strongest decodable cell,
    held steady (hysteresis) so it does not flap between two equally strong cells; --lock pins the first pick and
    --pick EARFCN:PCI forces one. Returns the chosen cell dict, or None if nothing qualifies."""
    lte = [c for c in seen.values() if c["rat"] == "LTE" and c.get("cell_id") is not None]
    if args.pick and ":" in args.pick:                   # forced EARFCN:PCI
        try:
            fe, fp = (int(x) for x in args.pick.split(":", 1))
        except ValueError:
            C.warn("  --pick wants EARFCN:PCI, e.g. --pick 6175:181"); return None
        chosen = next((c for c in lte if c["freq"] == fe and c["pci"] == fp), None)
    else:                                                # strongest, with hysteresis / lock
        strong = sorted((c for c in lte if c["level"] >= args.pick_floor), key=lambda c: -c["level"])
        cur = next((c for c in strong if (c["freq"], c["pci"]) == state.get("key")), None)
        if not strong:
            chosen = None
        elif cur is None:
            chosen = strong[0]                           # current pick gone (or first run) -> strongest
        elif args.lock:
            chosen = cur                                 # pinned to the first pick
        elif (strong[0]["freq"], strong[0]["pci"]) != (cur["freq"], cur["pci"]) \
                and strong[0]["level"] >= cur["level"] + args.relock_margin:
            chosen = strong[0]                           # another cell is clearly stronger -> switch
        else:
            chosen = cur                                 # hold the current pick
    if chosen is None:
        return None
    state["key"] = (chosen["freq"], chosen["pci"])
    write_target(chosen, args)
    return chosen


def write_target(cell, args):
    """Write the chosen cell's partial fingerprint to the handover file (EARFCN, PCI, Cell ID, operator). The
    SDR fills in CFO, frame timing and bandwidth when it decodes; those are what isolate a clone, and the modem
    cannot measure them. The file holds exactly the one current target so df/blade.py --watch-target can follow
    it without ambiguity."""
    import json
    import core.df_target as df_target
    mcc = mnc = None
    digits = re.sub(r"\D", "", cell.get("plmn") or "")
    if len(digits) >= 5:
        mcc, mnc = digits[:3], digits[3:]
    shaped = {"pci": cell["pci"], "earfcn": cell["freq"], "band": band_of(cell["freq"]), "mhz": None,
              "offset": None, "timing_ms": None, "mib": None, "ports": None, "mib_hex": None, "sib1_hex": None,
              "status": "modem", "ident": {"cell_id": cell.get("cell_id"), "enb": cell.get("enb"),
                                           "sector": cell.get("sector"), "tac": cell.get("tac"), "mcc": mcc,
                                           "mnc": mnc, "operator": operator(cell.get("plmn"))}}
    fp = df_target.fingerprint(shaped, source="modem_scan", radio="CALYX")
    path = os.path.expanduser(args.target)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"targets": [fp]}, fh, indent=1, default=str)
    give_back(path)
    C.info("  handover target -> EARFCN %d PCI %d (%s, Cell ID %s, %d dBm)%s -> %s"
           % (cell["freq"], cell["pci"], operator(cell.get("plmn")), cell.get("cell_id"), cell["level"],
              "  [locked]" if args.lock else "", path))


def run_sdr(todo, extra):
    """Decode the same cells with the SDR right now (lte/decode.py as the normal user, not root)."""
    import subprocess
    cmd = [sys.executable, os.path.join(HERE, "lte/decode.py")] + cells_arg(todo) + ["--only"] + extra
    user = os.environ.get("SUDO_USER")
    if user and user != "root":
        cmd = ["sudo", "-u", user, "env", "LD_LIBRARY_PATH=/usr/local/lib"] + cmd
    C.heading("SDR: decoding the same cells now")
    print("  " + " ".join(cmd[cmd.index(sys.executable):]), flush=True)
    env = dict(os.environ, LD_LIBRARY_PATH="/usr/local/lib")
    try:
        subprocess.run(cmd, env=env)
    except KeyboardInterrupt:
        pass


# 2G band numbers AT^NETSCAN=0,<band> takes (modems/band_probe.py on the ALA440_A.57.8 firmware, 18 Dec): 2 = 1800
# MHz. The plain 2G scan (AT^NETSCAN=0) came back with only 900 MHz cells, so 1800 gets a scan of its own.
GSM_1800 = 2


def job_name(rat, band):
    if rat == "gsm" and band == GSM_1800:
        return "2G 1800"
    if rat == "gsm" and band is None:
        return "2G (900)"
    return ("%s band %s" % (rat.upper(), band)) if band else "all of %s" % rat.upper()


def usual_jobs(rats, args):
    """This modem's own scans each pass: every network of its role; 4G band by band when --lte-bands is given; 2G
    900 (the plain 2G scan) and 1800 (its own scan - the plain one only reports 900), or just the --gsm-bands."""
    if args.band:
        return [(rat, band) for rat in rats for band in args.band]
    gsm, lte = getattr(args, "gsm_bands", None), args.lte_bands
    if rats == ["all"] and not lte and not gsm:
        return [("all", None), ("gsm", GSM_1800)]
    out = []
    for rat in (["gsm", "umts", "lte"] if rats == ["all"] else rats):
        if rat == "gsm":
            out += [("gsm", GSM_1800 if b == 1800 else None) for b in (gsm or [900, 1800])]
        elif rat == "lte":
            out += [("lte", b) for b in lte] if lte else [("lte", None)]
        else:
            out.append((rat, None))
    return out


def main():
    ap = argparse.ArgumentParser(description="Reference cell scan with the CALYX / ALA440 modem (AT^NETSCAN).",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--port", help="modem AT port (default: find it, usually /dev/ttyUSB2)")
    ap.add_argument("--rat", nargs="+", choices=sorted(RAT), default=["lte"],
                    help="what to scan: gsm, umts, lte or all; several (e.g. --rat gsm umts) are scanned one "
                         "after the other each loop (default lte)")
    ap.add_argument("--imei", help="use the CALYX with this IMEI (or its last digits) when two are plugged in")
    ap.add_argument("--usb", help="use the CALYX plugged in at this USB position (e.g. 3-4; the dashboard's Modems page "
                    "lists them) when two are plugged in")
    ap.add_argument("--usb-auto", dest="usb_auto", action="store_true",
                    help="the --usb socket was only the first free Calyx (not bound by you): if nothing answers there "
                         "for a minute, use any other free Calyx instead")
    ap.add_argument("--earfcn", type=int, nargs="+",
                    help="only these LTE carriers (the modem scans their band; other carriers are left out)")
    ap.add_argument("--band", type=int, nargs="+", help="only these bands (LTE e.g. 20 3 1 8 7; GSM 1=900 2=1800)")
    ap.add_argument("--gsm-bands", dest="gsm_bands", type=int, nargs="+", choices=[900, 1800], metavar="MHZ",
                    help="2G: only these bands (900 and / or 1800); default both, each its own scan")
    ap.add_argument("--lte-bands", dest="lte_bands", type=int, nargs="+", metavar="BAND",
                    help="limit only the 4G scans to these bands (2G / 3G still scanned whole), e.g. 3 20")
    ap.add_argument("--timeout", type=float, default=180,
                    help="seconds to wait per scan before the modem counts as stuck and its radio is restarted "
                         "(default 180)")
    ap.add_argument("--loop", action="store_true", help="scan again and again; the table keeps every cell seen")
    ap.add_argument("--plan", metavar="FILE",
                    help="follow the targets: read this plan (modem_plan.json, written by the dashboard) before "
                         "every pass and scan what it asks for (e.g. only 4G band 20); every few passes, and when "
                         "the plan is empty, the usual --rat scan")
    ap.add_argument("--plan-slot", default=None, metavar="SLOT",
                    help="this Calyx's name in the plan (calyx1 / calyx2): with two Calyx the plan shares the work out")
    ap.add_argument("--raw", action="store_true", help="also print the modem's raw answer")
    ap.add_argument("--sdr", action="store_true",
                    help="then decode the same cells with the SDR (lte/decode.py) and show the comparison again")
    ap.add_argument("--sdr-args", default="",
                    help="extra lte/decode.py options for --sdr, e.g. '--dual --retries 4'")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    ap.add_argument("--pick", nargs="?", const="strongest", default=None, metavar="MODE",
                    help="hand ONE cell to the direction-finding SDR each loop: --pick (strongest decodable cell) "
                         "or --pick EARFCN:PCI to force one. Writes the handover file --target.")
    ap.add_argument("--target", default=os.path.join(FIELD, "df_target.json"), metavar="FILE",
                    help="handover file written for --pick / df/blade.py --watch-target (default "
                         "~/field/df_target.json, resolved to the real user even under sudo)")
    ap.add_argument("--pick-floor", dest="pick_floor", type=float, default=-110.0, metavar="DBM",
                    help="when auto-picking, ignore cells weaker than this RSRP (default -110 dBm; the SDR cannot "
                         "decode much below this)")
    ap.add_argument("--lock", action="store_true",
                    help="hold the first picked cell for the whole run; do not switch to a stronger one")
    ap.add_argument("--relock-margin", dest="relock_margin", type=float, default=6.0, metavar="DB",
                    help="only switch the picked target when another cell is at least this many dB stronger "
                         "(default 6), so it does not flap between equally strong cells")
    args, passthrough = ap.parse_known_args()
    if passthrough and not args.sdr:
        ap.error("unrecognised arguments: %s" % " ".join(passthrough))
    args.sdr_args = " ".join(passthrough + args.sdr_args.split())
    if args.no_color:
        C.set_colour(False)
    os.makedirs(os.path.dirname(RAW), exist_ok=True)
    if args.usb:
        os.environ["FBS_MODEM_USB"] = args.usb
    if args.loop and not args.port:
        port = _probe_ports(args.imei)
        if port:
            fd = open_port(port)
            command(fd, "ATE0", 2)
        else:
            load_driver()
            fd, port = wait_for_modem(args, "no modem answering yet%s" % (" at USB %s" % args.usb if args.usb else ""))
    else:
        port = find_port(args.port, args.imei)
        fd = open_port(port)
        command(fd, "ATE0", 2)
    C.info("modem on %s" % port)
    fun = command(fd, "AT+CFUN?", 3)
    if "+CFUN: 1" not in fun:                         # radio off (flight mode): the scan needs it on
        C.info("radio was off (%s) - switching it on" % " ".join(fun.split()))
        command(fd, "AT+CFUN=1", 15)
        time.sleep(3)
    if args.earfcn:
        bands = sorted({band_of(e) for e in args.earfcn} - {None})
        if not bands:
            ap.error("no known LTE band for EARFCN %s" % args.earfcn)
        args.band = sorted(set(args.band or []) | set(bands))
        C.info("EARFCN %s -> scanning band %s" % (" ".join(map(str, args.earfcn)), " ".join(map(str, args.band))))
    keep = (lambda f: f in args.earfcn) if args.earfcn else (lambda f: True)
    rats = list(dict.fromkeys(args.rat))                 # "--rat gsm umts" -> one scan of each, every loop
    if "all" in rats:
        rats = ["all"]
    if len(rats) > 1:
        C.info("scanning %s one after the other each loop" % " + ".join(r.upper() for r in rats))
    seen, neigh, n, pick_state = {}, {}, 0, {}
    stuck = 0
    try:
        while True:
            n += 1
            jobs = usual_jobs(rats, args)
            plan = MP.read(args.plan) if args.plan else None
            pj = MP.calyx_jobs(plan, n, args.plan_slot)
            if not pj and (plan or {}).get("calyx") and MP._full_pass(plan, n):
                C.info("pass %d: the usual full scan - every %dth pass, so cells that are not targets are found too"
                       % (n, plan.get("full_every") or MP.FULL_EVERY))
            if pj:
                jobs = pj
                C.info("pass %d: following the targets - %s" % (n, ", ".join(job_name(r, b) for r, b in pj)))
            for rat, band in jobs:
                try:
                    lines = scan(fd, RAT[rat], band, args.timeout)
                except OSError as e:
                    fd, port = _reconnect(fd, port, args, e)
                    continue
                if not any(l.strip() in ("OK", "ERROR") or "CME ERROR" in l for l in lines):
                    stuck += 1                           # no answer at all: the modem hung on this scan
                    try:
                        _unstick(fd, stuck)
                    except OSError:
                        pass
                    if stuck >= 3:
                        stuck = 0
                        C.warn("  the modem hung on 3 scans in a row - re-plugging it")
                        usb_rebind(args.usb or usb_device(port))
                        fd, port = _reconnect(fd, port, args, "re-plugged after 3 hung scans")
                    continue
                stuck = 0
                if args.raw:
                    print("\n".join("   | " + l for l in lines if l.strip()), flush=True)
                cells = parse(lines)
                now = time.time()
                for c in cells:
                    c["first"] = c["last"] = now
                if not cells and any(l.strip() not in ("", "OK") for l in lines):
                    C.warn("  answer not understood - raw text saved in %s; run with --raw and send it" % RAW)
                save(cells)
                for c in cells:
                    key = (c["rat"], c["freq"], c.get("pci", c.get("bsic", c.get("psc"))), c["cell_id"])
                    old = seen.get(key)
                    if old is not None:
                        c["first"], c["times"] = old["first"], old.get("times", 1) + 1
                        if c["level"] < old["level"]:
                            c["level"], c["rsrq"] = old["level"], old.get("rsrq")
                    seen[key] = c
            try:
                nb = neighbours(fd) if any(r in ("lte", "all") for r, _b in jobs) else []
            except OSError as e:
                nb = []
                fd, port = _reconnect(fd, port, args, e)
            for c in nb:
                key = (c["freq"], c["pci"])
                if key not in neigh or c["rsrp"] > neigh[key]["rsrp"]:
                    neigh[key] = c
            for path in (RAW, OUT_CSV):
                give_back(path)
            C.heading("Scan %d - %s" % (n, time.strftime("%H:%M:%S")))
            todo = show([c for c in seen.values() if keep(c["freq"])], sdr_results(),
                        [x for x in neigh.values() if keep(x["freq"])])
            if args.pick is not None:
                if pick_target(seen, args, pick_state) is None:
                    C.warn("  no cell above %.0f dBm to hand over yet" % args.pick_floor)
            if args.sdr and todo:
                os.close(fd)
                run_sdr(todo, args.sdr_args.split())
                C.heading("Modem vs SDR after the SDR run")
                show(list(seen.values()), sdr_results(), neigh.values())
                fd = open_port(port)
                command(fd, "ATE0", 2)
            if not args.loop:
                break
    except KeyboardInterrupt:
        print("")
        C.clear_status()
        if seen:
            show(list(seen.values()), sdr_results(), neigh.values())
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
    C.info("results added to %s" % OUT_CSV)
    return 0


if __name__ == "__main__":
    sys.exit(main())

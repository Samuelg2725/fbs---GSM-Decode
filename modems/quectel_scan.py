#!/usr/bin/env python3
"""5G (and 4G) cell scan with the Quectel RG255C modem (Teltonika EBD070): every 5G cell it hears, again and again.

  sudo python3 modems/quectel_scan.py --loop             # 5G cells, sweep after sweep, until Ctrl-C
  sudo python3 modems/quectel_scan.py --loop --rat both  # 5G and 4G cells
  sudo python3 modems/quectel_scan.py --port /dev/ttyUSB2

This is the 5G modem's job in the three-modem rig (the two CALYX modems do 2G and 4G with modems/calyx_scan.py). It uses
the Quectel's AT+QSCAN, which works without a SIM and lists the cells of every operator with their channel
(NR-ARFCN), PCI, Cell ID, TAC, band and signal (RSRP / RSRQ). Each sweep goes to ~/field/modem5g_cells.csv (the
dashboard's "Modem 5G" table reads it) and is printed as a table, with how long the sweep took.

The port is found by asking every serial port what it is (ATI), so it does not matter which ttyUSB number Linux
gave it. ModemManager (Ubuntu's mobile-data service) also talks to Quectel modems and steals their replies -
if it is running, stop it first:  sudo systemctl stop ModemManager
"""
import argparse
import glob
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 modems/quectel_scan.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402
from modems.probe import open_port, command          # noqa: E402
from modems.calyx_scan import claim, release                # noqa: E402  (one program per modem: the CALYX scans skip it)
import modems.plan as MP                                  # noqa: E402

FIELD = C.field_dir()
OUT_CSV = os.path.join(FIELD, "modem5g_cells.csv")
RAW = os.path.join(FIELD, "modem5g_raw.txt")
HEADER = ("utc,pass,rat,arfcn,mhz,band,pci,operator,plmn,tac,cell_id,rsrp,rsrq,srxlev,scs_khz,bw_rb,cellkey,"
          "scan_s\n")
QSCAN_RE = re.compile(r'\+QSCAN:\s*"(NR5G|LTE)",(.*)')
SCS_KHZ = {"0": 15, "1": 30, "2": 60, "3": 120, "4": 240}
# 5G bands in use or licensed in the UK. n78 covers the 3.4-3.8 GHz cells; n77 is a superset of the same range, so
# searching both scans 3.5 GHz twice - it is left out. n79 (4.4-5 GHz), n41 etc. are not used here.
UK_NR_BANDS = "1:3:7:8:20:28:38:40:78"
BANDS_ORIG = os.path.join(FIELD, "quectel_nr5g_band_orig.txt")
BAND_RE = re.compile(r'"nr5g_band",\s*([\d:]+)')
LTE_ORIG = os.path.join(FIELD, "quectel_lte_band_orig.txt")
LTE_BAND_RE = re.compile(r'"lte_band",\s*([\d:]+)')


def nr_arfcn_to_mhz(n):
    """3GPP 38.104 global frequency raster."""
    if n < 600000:
        return n * 0.005
    if n < 2016667:
        return 3000.0 + (n - 600000) * 0.015
    return 24250.08 + (n - 2016667) * 0.06


def _hex(s):
    s = (s or "").strip()
    if not s or s == "-":
        return None
    try:
        return int(s, 16)
    except ValueError:
        return None


def _int(s):
    try:
        return int((s or "").strip())
    except ValueError:
        return None


def parse(text):
    """AT+QSCAN reply -> cells. One physical cell broadcast for two operators (shared networks, e.g. Vodafone and
    Three) comes back as two lines with the same channel, PCI and Cell ID: they are merged into one cell."""
    cells = {}
    for line in text.splitlines():
        m = QSCAN_RE.search(line)
        if not m:
            continue
        rat, f = m.group(1), [x.strip().strip('"') for x in m.group(2).split(",")]
        if len(f) < 12:
            continue
        mcc, mnc = f[0], f[1]
        arfcn, pci, rsrp, rsrq, srx = _int(f[2]), _int(f[3]), _int(f[4]), _int(f[5]), _int(f[6])
        if arfcn is None or pci is None:
            continue
        if rat == "NR5G":
            scs, cid, tac, bw, band = SCS_KHZ.get(f[7], ""), _hex(f[8]), _hex(f[9]), _int(f[10]), _int(f[11])
            mhz = round(nr_arfcn_to_mhz(arfcn), 2)
            rat_s, band_s = "NR", ("n%d" % band if band is not None else "")
        else:                                    # "LTE",MCC,MNC,EARFCN,PCI,RSRP,RSRQ,srxlev,squal,cellID,TAC,bw,band
            scs, cid, tac, bw, band = "", _hex(f[8]), _hex(f[9]), _int(f[10]), _int(f[11])
            mhz = ""
            rat_s, band_s = "LTE", ("%d" % band if band is not None else "")
        plmn = mcc + mnc
        op = C.operator(mcc, mnc) or plmn
        key = "%s:%d:%d" % (rat_s, arfcn, pci)
        c = cells.get(key)
        if c:                                    # same cell, another operator on it
            if op not in c["operator"].split("/"):
                c["operator"] += "/" + op
                c["plmn"] += "/" + plmn
            c["tac"] = c["tac"] if c["tac"] is not None else tac
            c["cell_id"] = c["cell_id"] if c["cell_id"] is not None else cid
            continue
        cells[key] = {"rat": rat_s, "arfcn": arfcn, "mhz": mhz, "band": band_s, "pci": pci, "operator": op,
                      "plmn": plmn, "tac": tac, "cell_id": cid, "rsrp": rsrp, "rsrq": rsrq, "srxlev": srx,
                      "scs_khz": scs, "bw_rb": bw, "cellkey": key}
    return sorted(cells.values(), key=lambda c: (c["rat"] != "NR", -(c["rsrp"] if c["rsrp"] is not None else -999)))


def usb_vendor(port):
    """USB vendor ID (e.g. '2c7c' = Quectel) of a serial port, from sysfs; None if unknown."""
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


def usb_reset_quectel():
    """Unplug-and-replug the Quectel in software: de-authorise then re-authorise its USB device (vendor 2c7c) in
    sysfs. Needs root (the dashboard runs as root). Returns how many devices were reset."""
    n = 0
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            vendor = open(os.path.join(d, "idVendor")).read().strip().lower()
        except OSError:
            continue                                 # a USB interface or hub entry, not a device: skip quietly
        if vendor != "2c7c":
            continue
        try:
            auth = os.path.join(d, "authorized")
            with open(auth, "w") as f:
                f.write("0")
            time.sleep(2)
            with open(auth, "w") as f:
                f.write("1")
            n += 1
        except OSError as e:
            C.warn("could not reset the Quectel's USB (%s) - run as root, or unplug and replug it" % e)
    return n


def quectel_on_usb():
    """Is a Quectel (vendor 2c7c) on the USB bus at all?"""
    for d in glob.glob("/sys/bus/usb/devices/*"):
        try:
            if open(os.path.join(d, "idVendor")).read().strip().lower() == "2c7c":
                return True
        except OSError:
            continue
    return False


def usb_kernel_notes(n=8):
    """The kernel's last USB messages about the modem (disconnects, resets, over-current) - the usual 'why'."""
    try:
        out = subprocess.run(["dmesg", "--ctime"], capture_output=True, text=True, timeout=5).stdout
    except Exception:                                # noqa: BLE001
        return []
    keep = re.compile(r"2c7c|disconnect|over-current|reset (high|super)speed|option1|qmi_wwan|ttyUSB|cdc_wdm|"
                      r"device descriptor read|unable to enumerate", re.I)
    return [l for l in out.splitlines() if keep.search(l)][-n:]


def diagnose(port):
    """-> (why, at_ok). Why a sweep got no answer: the modem left the USB, its AT port is dead, or it answers AT
    but the sweep itself hangs inside the modem."""
    if not quectel_on_usb():
        return "the Quectel has dropped off the USB (power, cable, hub or heat) - it is not on the bus", False
    if not port or not os.path.exists(port):
        return "the Quectel is on the USB but its AT port %s has gone (it re-enumerated)" % port, False
    if modemmanager_running() and not os.path.exists("/etc/udev/rules.d/77-fbs-modem-ignore.rules"):
        return "ModemManager is running and may be taking the modem's replies", False
    try:
        fd = open_port(port)
    except OSError as e:
        return "cannot open %s (%s)" % (port, e), False
    try:
        os.write(fd, b"AT\r")                          # any character aborts a sweep still running
        time.sleep(0.3)
        ok = "OK" in command(fd, "AT", 3)
    except OSError:
        ok = False
    finally:
        os.close(fd)
    if ok:
        return "the modem answers AT but the sweep never finished (its scanner hung)", True
    return "the modem is on the USB but does not answer AT (firmware hung)", False


def heal(port, step, bands):
    """Try to bring a stuck Quectel back. step 1: abort + retry (done by diagnose); 2: reboot the modem
    (AT+CFUN=1,1); 3+: USB reset (like unplugging it). Returns the AT port to use next (may change), or None."""
    if step >= 2:
        did = False
        if step == 2 and port and os.path.exists(port):
            try:
                fd = open_port(port)
                try:
                    did = "OK" in command(fd, "AT+CFUN=1,1", 5)
                finally:
                    os.close(fd)
            except OSError:
                did = False
            if did:
                C.warn("  self-heal: rebooting the modem (AT+CFUN=1,1) - back in about 30 s")
        if not did:
            C.warn("  self-heal: resetting the Quectel's USB (like unplugging and replugging it)")
            usb_reset_quectel()
        time.sleep(20)
        release(port)
        port = find_port(None, wait_s=120, reset_after_s=10 ** 6)
        if port:
            C.info("  self-heal: the Quectel is back on %s" % port)
            if bands:
                try:
                    set_bands(port, bands, quiet=True)
                except Exception:                    # noqa: BLE001
                    pass
    return port


def find_port(given, wait_s=180, reset_after_s=100):
    """The Quectel's AT port. A modem still finishing a sweep from a scan that was just stopped answers nothing
    for up to ~2 min, so if a Quectel is plugged in (USB vendor 2c7c) but silent, keep asking until it answers.
    If it is still silent after `reset_after_s` it has hung: reset its USB once (like unplugging it) and wait for
    it to come back."""
    t0 = time.time()
    reset_at = None
    while True:
        p = _find_port_once(given)
        if p:
            C.clear_status()
            if reset_at:
                C.info("the Quectel answered again after a USB reset")
            return p
        ports = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"))
        qports = [q for q in ports if usb_vendor(q) == "2c7c"]
        coming_back = reset_at is not None and time.time() - reset_at < 60
        if (not qports and not coming_back) or time.time() - t0 > wait_s + (90 if reset_at else 0):
            C.clear_status()
            if reset_at:
                C.warn("the Quectel did not come back after a USB reset - unplug and replug it (or power-cycle "
                       "the EBD070)")
            return None
        users = port_users(qports)
        if users and time.time() - t0 < 25:
            # often just another scan briefly testing ports while it starts up - wait for it to let go
            C.status("  Quectel port is open in %s (pid %s) - waiting for it to let go (%.0f s)..."
                     % (users[0][0].split(" ")[1] if " " in users[0][0] else users[0][0], users[0][1], time.time() - t0))
            time.sleep(2)
            continue
        if users:
            C.clear_status()
            C.warn("the Quectel is in use by another program: %s\n  stop it first (e.g. sudo kill %s), then start "
                   "this again" % ("; ".join("%s (pid %s) on %s" % u for u in users),
                                   " ".join(sorted({str(u[1]) for u in users}))))
            return None
        if reset_at is None and qports and time.time() - t0 > reset_after_s:
            C.clear_status()
            C.warn("the Quectel has not answered for %.0f s - it looks hung, resetting its USB (like unplugging it)"
                   % (time.time() - t0))
            if usb_reset_quectel():
                reset_at = time.time()
                time.sleep(5)
                continue
            reset_at = time.time()            # could not reset: do not try again, just wait out the rest
        C.status("  Quectel is plugged in but busy (probably finishing the last sweep) - waiting %.0f s%s..."
                 % (time.time() - t0, " (after a USB reset)" if reset_at else ""))
        time.sleep(3)


def port_users(ports):
    """Other processes holding any of these serial ports open -> [(name, pid, port)] (from /proc/*/fd)."""
    want = {os.path.realpath(p): p for p in ports}
    out, me = [], os.getpid()
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == me:
            continue
        try:
            fds = os.listdir("/proc/%s/fd" % pid)
        except OSError:
            continue
        for fd in fds:
            try:
                tgt = os.readlink("/proc/%s/fd/%s" % (pid, fd))
            except OSError:
                continue
            if tgt in want:
                try:
                    cmd = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(errors="replace").strip()
                except OSError:
                    cmd = "?"
                out.append((cmd[:80] or "?", int(pid), want[tgt]))
                break
    return out


def _find_port_once(given):
    if given:
        claim(given)
        return given
    ports = sorted(glob.glob("/dev/ttyUSB*") + glob.glob("/dev/ttyACM*"), key=lambda p: (len(p), p))
    quectel = [p for p in ports if usb_vendor(p) == "2c7c"]
    for p in (quectel or ports):                     # only the Quectel's own ports when sysfs can tell us
        if not claim(p):
            continue                                 # a modem another scan is using: do not talk to it
        found = False
        try:
            fd = open_port(p)
        except OSError:
            release(p)
            continue
        try:
            if "OK" in command(fd, "AT", 1.5):
                ident = command(fd, "ATI", 2.5)
                found = "Quectel" in ident or "RG255" in ident
        finally:
            os.close(fd)
        if found:
            return p                                 # keep the claim while we run
        release(p)
    return None


def nr_bands(fd):
    m = BAND_RE.search(command(fd, 'AT+QNWPREFCFG="nr5g_band"', 5))
    return m.group(1) if m else None


def set_bands(port, want, quiet=False):
    """Make the modem search only these 5G bands. The setting is stored in the modem, so the first time we change
    it the original list is saved to quectel_nr5g_band_orig.txt - --restore-bands puts it back."""
    fd = open_port(port)
    try:
        cur = nr_bands(fd)
        if cur is None:
            C.warn("  could not read the modem's 5G band list - sweeping all bands")
            return False
        if cur == want:
            return True
        if not os.path.exists(BANDS_ORIG):
            os.makedirs(FIELD, exist_ok=True)
            with open(BANDS_ORIG, "w") as fh:
                fh.write(cur + "\n")
        r = command(fd, 'AT+QNWPREFCFG="nr5g_band",%s' % want, 10)
        if "OK" not in r:
            C.warn("  the modem refused the band list (%s) - sweeping all bands" % r.strip())
            return False
        if not quiet:
            C.info("  5G bands set to %s (was %s; saved in %s)" % (want, cur, BANDS_ORIG))
        return True
    finally:
        os.close(fd)


def lte_bands(fd):
    m = LTE_BAND_RE.search(command(fd, 'AT+QNWPREFCFG="lte_band"', 5))
    return m.group(1) if m else None


def set_lte_bands(port, want, quiet=False):
    """The same for 4G (AT+QNWPREFCFG="lte_band"): stored in the modem, original saved to quectel_lte_band_orig.txt
    the first time, put back by --restore-bands."""
    global LTE_BASE
    fd = open_port(port)
    try:
        cur = lte_bands(fd)
        if cur is None:
            C.warn("  could not read the modem's 4G band list - sweeping all 4G bands")
            return False
        if LTE_BASE is None:
            LTE_BASE = cur
        if cur == want:
            return True
        if not os.path.exists(LTE_ORIG):
            os.makedirs(FIELD, exist_ok=True)
            with open(LTE_ORIG, "w") as fh:
                fh.write(cur + "\n")
        r = command(fd, 'AT+QNWPREFCFG="lte_band",%s' % want, 10)
        if "OK" not in r:
            C.warn("  the modem refused the 4G band list (%s) - sweeping all 4G bands" % r.strip())
            return False
        if not quiet:
            C.info("  4G bands set to %s (was %s; saved in %s)" % (want, cur, LTE_ORIG))
        return True
    finally:
        os.close(fd)


LTE_BASE = None                                      # the modem's own 4G list, read the first time it is changed


def restore_bands(port):
    if os.path.exists(LTE_ORIG):
        orig = open(LTE_ORIG).read().strip()
        fd = open_port(port)
        try:
            r = command(fd, 'AT+QNWPREFCFG="lte_band",%s' % orig, 10)
        finally:
            os.close(fd)
        if "OK" in r:
            os.remove(LTE_ORIG)
            C.info("4G band list restored to %s" % orig)
    if not os.path.exists(BANDS_ORIG):
        C.info("nothing to restore - the 5G band list was never changed by this tool")
        return 0
    orig = open(BANDS_ORIG).read().strip()
    fd = open_port(port)
    try:
        r = command(fd, 'AT+QNWPREFCFG="nr5g_band",%s' % orig, 10)
    finally:
        os.close(fd)
    if "OK" not in r:
        C.warn("the modem refused: %s" % r.strip())
        return 1
    os.remove(BANDS_ORIG)
    C.info("5G band list restored to %s" % orig)
    return 0


def modemmanager_running():
    try:
        return subprocess.run(["systemctl", "is-active", "--quiet", "ModemManager"]).returncode == 0
    except OSError:
        return False


def show(cells, npass, secs):
    t = C.Table(["Tech", "Channel", "MHz", "Band", "PCI", "Operator", "Cell ID", "TAC", "RSRP", "RSRQ"],
                align={k: "right" for k in ("Channel", "MHz", "PCI", "Cell ID", "RSRP", "RSRQ")})
    for c in cells:
        t.add(["5G" if c["rat"] == "NR" else "4G", c["arfcn"], c["mhz"] or "-", c["band"], c["pci"],
               C.op_cell(c["operator"]), (c["cell_id"] if c["cell_id"] is not None else "-", "green+bold"),
               "%X" % c["tac"] if c["tac"] is not None else "-",
               c["rsrp"] if c["rsrp"] is not None else "-", c["rsrq"] if c["rsrq"] is not None else "-"])
    nr = sum(1 for c in cells if c["rat"] == "NR")
    t.show("Pass %d: %d 5G cell(s)%s  (sweep took %.0f s)" % (
        npass, nr, (", %d 4G cell(s)" % (len(cells) - nr)) if len(cells) > nr else "", secs))


def save(cells, npass, secs):
    os.makedirs(FIELD, exist_ok=True)
    new = not os.path.exists(OUT_CSV)
    with open(OUT_CSV, "a") as fh:
        if new:
            fh.write(HEADER)
        now = C.utc_iso()
        for c in cells:
            fh.write(",".join(str(v) if v is not None else "" for v in (
                now, npass, c["rat"], c["arfcn"], c["mhz"], c["band"], c["pci"], c["operator"], c["plmn"],
                "%X" % c["tac"] if c["tac"] is not None else "", c["cell_id"], c["rsrp"], c["rsrq"], c["srxlev"],
                c["scs_khz"], c["bw_rb"], c["cellkey"], round(secs, 1))) + "\n")



def keep_plan_bands(cells, pq):
    """-> (cells on the plan's bands, how many left out). pq = (rat, nr_bands "28:78" or None, lte_bands or None):
    None = every band of that kind; a kind the plan does not scan (rat "lte" / "nr") is left out."""
    rat, nrb, lteb = pq
    nr_ok = None if not nrb else {s for s in str(nrb).split(":")}
    lte_ok = None if not lteb else {s for s in str(lteb).split(":")}
    keep = []
    for c in cells:
        b = str(c.get("band") or "").lstrip("nNbB")
        if not b:                                         # no band in the answer: work it out from the channel
            b = str((MP.nr_band if c.get("rat") == "NR" else MP.lte_band)(c.get("arfcn")) or "")
        if c.get("rat") == "NR":
            ok = rat in ("nr", "both") and (nr_ok is None or b in nr_ok)
        else:
            ok = rat in ("lte", "both") and (lte_ok is None or b in lte_ok)
        if ok:
            keep.append(c)
    return keep, len(cells) - len(keep)

def main():
    ap = argparse.ArgumentParser(description="5G/4G cell scan with the Quectel RG255C (EBD070).",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--rat", choices=("nr", "lte", "both"), default="nr", help="5G only (default), 4G only, or both")
    ap.add_argument("--loop", action="store_true", help="sweep again and again until Ctrl-C")
    ap.add_argument("--port", help="the Quectel's AT port (default: find it by asking each port)")
    ap.add_argument("--uk", action="store_true",
                    help="search only UK 5G bands (%s) - much shorter sweeps. Stored in the modem; the original "
                         "list is saved first" % UK_NR_BANDS)
    ap.add_argument("--bands", help="search only these 5G bands, e.g. 8:28:78 (stored in the modem, like --uk)")
    ap.add_argument("--lte-bands", dest="lte_bands",
                    help="search only these 4G bands, e.g. 3:20 (stored in the modem; the original is saved first)")
    ap.add_argument("--restore-bands", action="store_true",
                    help="put the modem's 5G band list back to what it was before --uk / --bands, then exit")
    ap.add_argument("--focus", action="store_true",
                    help="with --loop: after a full sweep, re-sweep only the bands that had cells. NOTE: on the "
                         "RG255C the sweep was seen to ignore the band list (n8 found with only n78 set) and a band "
                         "change straight before a sweep made it return empty - so this is off by default")
    ap.add_argument("--full-every", dest="full_every", type=int, default=5, metavar="N",
                    help="with --focus: a full sweep every N passes (default 5)")
    ap.add_argument("--plan", metavar="FILE",
                    help="follow the targets: read this plan (modem_plan.json, written by the dashboard) before "
                         "every pass - 4G, 5G or both, and the 5G bands of the targets; every few passes, and when "
                         "the plan is empty, the usual --rat sweep")
    ap.add_argument("--timeout", type=float, default=300, help="longest to wait for one sweep, s (default 300)")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    args = ap.parse_args()
    if args.no_color:
        C.set_colour(False)
    if modemmanager_running():
        if not os.path.exists("/etc/udev/rules.d/77-fbs-modem-ignore.rules"):
            C.warn("ModemManager is running and will steal the Quectel's replies (sweeps come back empty).\n"
                   "  Fix it once for good:  sudo sh setup/modem_ignore.sh    (or now: sudo systemctl stop ModemManager)")
    port = find_port(args.port)
    if not port:
        sys.exit("No Quectel AT port found. Is the EBD070 plugged in (lsusb shows 2c7c:0316)? If ModemManager is "
                 "running, stop it: sudo systemctl stop ModemManager")
    if args.restore_bands:
        return restore_bands(port)
    if args.lte_bands:
        set_lte_bands(port, args.lte_bands)
    full = args.bands or (UK_NR_BANDS if args.uk else None)
    if full:
        set_bands(port, full)
    if args.focus and not full:
        fd = open_port(port)
        try:
            full = nr_bands(fd)                      # focus needs the full list to go back to
        finally:
            os.close(fd)
    focus = None                                     # bands that had cells on the last full sweep, e.g. "8:78"
    focus_on = args.focus and args.loop and args.rat == "nr" and bool(full)
    mode = {"lte": 1, "nr": 2, "both": 3}[args.rat]
    cmd = "AT+QSCAN=%d,1" % mode
    base = full                                      # the 5G band list to go back to after a target plan
    if args.plan and not base:
        try:
            fd = open_port(port)
            try:
                base = nr_bands(fd)
            finally:
                os.close(fd)
        except OSError:
            base = None
    applied = base
    lte_applied = [args.lte_bands]
    C.info("Quectel on %s - %s sweeps with %s. Ctrl-C to stop." % (port, {"nr": "5G", "lte": "4G",
                                                                          "both": "5G + 4G"}[args.rat], cmd))
    npass = 0
    fails = 0
    try:
        while True:
            npass += 1
            if focus_on:
                use_focus = focus and (npass - 1) % max(1, args.full_every) != 0
                set_bands(port, focus if use_focus else full, quiet=True)
                what = ("only band(s) %s (full sweep every %d)" % (focus, args.full_every) if use_focus
                        else "full sweep %s" % full)
                C.info("  pass %d: %s" % (npass, what))
            cmd = "AT+QSCAN=%d,1" % mode
            plan = MP.read(args.plan) if args.plan else None
            pq = MP.quectel_pass(plan, npass)
            if not pq and (plan or {}).get("quectel"):
                C.info("  pass %d: the usual full scan - every %dth pass, so cells that are not targets are found too"
                       % (npass, plan.get("full_every") or MP.FULL_EVERY))
            if pq:
                cmd = "AT+QSCAN=%d,1" % {"lte": 1, "nr": 2, "both": 3}[pq[0]]
                C.info("  pass %d: following the targets - %s" % (npass, {"lte": "4G", "nr": "5G", "both": "5G + 4G"}[
                    pq[0]] + (" (5G band n%s)" % ", n".join(pq[1].split(":")) if pq[1] and pq[0] != "lte" else "")
                    + (" (4G band %s)" % ", ".join(pq[2].split(":")) if pq[2] and pq[0] != "nr" else "")))
            if args.plan and not focus_on:
                changed = False
                want = (pq[1] if pq and pq[1] and pq[0] != "lte" else None) or base
                if want and want != applied:
                    if set_bands(port, want, quiet=True):
                        applied, changed = want, True
                lwant = (pq[2] if pq and pq[2] and pq[0] != "nr" else None) or args.lte_bands or LTE_BASE
                if lwant and lwant != lte_applied[0]:
                    if set_lte_bands(port, lwant, quiet=True):
                        lte_applied[0], changed = lwant, True
                if changed:
                    time.sleep(5)                    # a sweep straight after a band change has come back empty
            text, secs = "", 0.0
            try:
                fd = open_port(port)
            except OSError as e:
                C.warn("  pass %d: cannot open %s (%s)" % (npass, port, e))
                fd = None
            try:
                if fd is None:
                    raise OSError("no port")
                command(fd, "ATE0", 2)
                t0 = time.time()
                C.status("  pass %d: modem sweeping (usually 30 s - 2 min)..." % npass)
                try:
                    text = command(fd, cmd, args.timeout)
                except KeyboardInterrupt:
                    # stopped mid-sweep: a character sent to a running Quectel command aborts it, so the modem
                    # is free straight away for the next start instead of sweeping on for up to 2 minutes
                    try:
                        os.write(fd, b"AT\r")
                        command(fd, "AT", 1.5)
                    except Exception:            # noqa: BLE001
                        pass
                    raise
                secs = time.time() - t0
            except OSError:
                pass
            finally:
                if fd is not None:
                    os.close(fd)
            C.clear_status()
            with open(RAW, "a") as fh:
                fh.write("=== %s pass %d %s (%.1f s)\n%s\n" % (C.utc_iso(), npass, cmd, secs, text))
            if "ERROR" in text or not text.strip():
                C.warn("  pass %d: %s after %.0f s%s" % (
                    npass, "modem said ERROR" if "ERROR" in text else "no answer", secs, ""))
                if not args.loop:
                    return 1
                fails += 1
                why, at_ok = diagnose(port)
                C.warn("  self-heal %d: %s" % (fails, why))
                for line in usb_kernel_notes():
                    print("     kernel: " + line, flush=True)
                with open(RAW, "a") as fh:
                    fh.write("=== %s self-heal %d: %s\n" % (C.utc_iso(), fails, why))
                step = 1 if (fails == 1 and at_ok) else (2 if fails <= 2 and at_ok else 3)
                if step == 1:
                    C.info("  self-heal: sweep aborted, trying again")
                    time.sleep(5)
                    continue
                if fails > 6:
                    sys.exit("the Quectel did not recover after %d tries - unplug and replug it (or power-cycle the "
                             "EBD070); the dashboard will try again later" % fails)
                port = heal(port, step, full) or port
                continue
            if fails:
                C.info("  self-heal: the Quectel is working again after %d failed pass(es)" % fails)
            fails = 0
            cells = parse(text)
            if pq:                                   # following targets: the sweep covers every band - keep theirs
                cells, dropped = keep_plan_bands(cells, pq)
                if dropped:
                    C.info("  pass %d: kept only the targets' bands (%d cell(s) on other bands left out - the "
                           "Quectel's sweep always covers every band)" % (npass, dropped))
            if focus_on and (not focus or (npass - 1) % max(1, args.full_every) == 0):
                seen = sorted({int(str(c["band"]).lstrip("nN")) for c in cells
                               if c["rat"] == "NR" and str(c["band"]).lstrip("nN").isdigit()})
                focus = ":".join(str(b) for b in seen) or None
            show(cells, npass, secs)
            save(cells, npass, secs)
            if not args.loop:
                break
    except KeyboardInterrupt:
        C.clear_status()
        print("")
    if args.plan and base and applied != base:
        try:
            set_bands(port, base, quiet=True)        # leave the modem on its usual list
        except Exception:                            # noqa: BLE001
            pass
    lback = args.lte_bands or LTE_BASE
    if args.plan and lback and lte_applied[0] != lback:
        try:
            set_lte_bands(port, lback, quiet=True)
        except Exception:                            # noqa: BLE001
            pass
    if focus_on:
        try:
            set_bands(port, full, quiet=True)        # leave the modem on the full list, not the focused one
        except Exception:                            # noqa: BLE001
            pass
    C.info("results added to %s" % OUT_CSV)
    return 0


if __name__ == "__main__":
    sys.exit(main())

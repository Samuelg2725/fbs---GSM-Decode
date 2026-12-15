"""The new dashboard's backend sections (served by webdash.py under /api/v2/...).

webdash.py keeps the process supervisor and the old page (/classic); this module adds:
  * settings      ~/field/dash_settings.json  - modem slots and roles, blade roles by serial, decode defaults, UI
  * modem slots   calyx1 / calyx2 / quectel, each off or given a role (2G / 4G / 2G+4G, 5G / 4G / 5G+4G)
  * cells         ONE table of every 2G/4G/5G cell the modems hear, joined with the SDR decodes, the decode
                  service's status and the target list
  * decode        the decode service's watch list (~/field/decode_watch.json), status and visit log
  * targets       ~/field/targets.json - typed in by hand now, pushed by the server API later; matched against
                  the cells, with optional auto-decode / auto-DF
  * system        htop-style: per-core CPU, frequency, temperatures, power, memory, processes, each tool's CPU
                  INCLUDING its child processes, CPU boost / power profile
  * files         pcaps, recordings, IQ, tool logs, CSVs

WD is the running webdash module (set by webdash itself - it runs as __main__, so it cannot be imported here).
"""
import csv
import glob
import json
import os
import re
import shutil
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import common as C                                      # noqa: E402
import dashboard as DB                                  # noqa: E402
import gain_learn as G                                  # noqa: E402
import sysmon                                           # noqa: E402

WD = None                                               # the webdash module (set by webdash.py)
MON = sysmon.SysMon(2.0)
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LOCK = threading.Lock()

CALYX_VENDOR = "1d12"
QUECTEL_VENDOR = "2c7c"

SLOTS = ("calyx1", "calyx2", "quectel")
CALYX_ROLES = {"2g": ("2G", ["--rat", "gsm"]), "3g": ("3G", ["--rat", "umts"]),
               "4g": ("4G", ["--rat", "lte", "--pick"]),
               "2g3g": ("2G + 3G", ["--rat", "gsm", "umts"]),
               "2g4g": ("2G + 4G", ["--rat", "gsm", "lte", "--pick"]),
               "3g4g": ("3G + 4G", ["--rat", "umts", "lte", "--pick"]),
               "all": ("2G + 3G + 4G (all)", ["--rat", "all", "--pick"])}
QUECTEL_ROLES = {"5g": ("5G", ["--rat", "nr"]), "4g": ("4G", ["--rat", "lte"]), "5g4g": ("5G + 4G", ["--rat", "both"])}
DEFAULTS = {
    "modems": {"calyx1": {"role": "2g", "usb": ""}, "calyx2": {"role": "4g", "usb": ""},
               "quectel": {"role": "5g", "uk": True}},
    "blades": {},                       # serial -> "decode" | "df" | "spare"
    "decode": {"dual": False, "gain": 30, "full_every_s": 10, "lost_after": 3, "gsm_full_secs": 2.3},
    "df": {"use_learned_gain": True},
    "auto": {"enabled": True},
    "region": {"uk": True},
    "array": {"tech": "lte", "chan": None, "id": None, "mhz": 1842.5, "spacing": 0.05, "geometry": "square",
              "method": "music", "average": 3, "gain": 30, "clock": "chain"},   # 4-antenna array (3 blades)
    "pi": {"enabled": False, "host": "fbs-pi.local", "port": 8010},   # modems on a Pi (pi_agent.py)             # False: scan every band, channels from what the modems hear
}


def field():
    return WD.FIELD_DIR if WD is not None and getattr(WD, "FIELD_DIR", None) else C.field_dir()


def fpath(name):
    return os.path.join(field(), name)


def _read_json(path, default):
    try:
        with open(path) as fh:
            v = json.load(fh)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, indent=1, default=str)
    os.replace(tmp, path)


def _merge(base, extra):
    out = json.loads(json.dumps(base))
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


# ------------------------------------------------------------------------------------------------- settings
def settings():
    return _merge(DEFAULTS, _read_json(fpath("dash_settings.json"), {}))


def save_settings(patch):
    with _LOCK:
        s = _merge(settings(), patch)
        _write_json(fpath("dash_settings.json"), s)
    return s


# --------------------------------------------------------------------------------------------- hardware (sysfs)
def _usb_devices(vendor):
    out = []
    for d in sorted(glob.glob("/sys/bus/usb/devices/*")):
        base = os.path.basename(d)
        if ":" in base:
            continue
        try:
            if open(os.path.join(d, "idVendor")).read().strip().lower() != vendor:
                continue
        except OSError:
            continue

        def rd(n, d=d):
            try:
                return open(os.path.join(d, n)).read().strip()
            except OSError:
                return ""
        ttys = sorted({os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "ttyUSB*"))} |
                      {os.path.basename(t) for t in glob.glob(os.path.join(d, "*", "tty", "ttyACM*"))})
        out.append({"usb": base, "product": rd("product"), "serial": rd("serial"), "ports": ttys,
                    "speed_mbps": int(rd("speed")) if rd("speed").isdigit() else None})
    return out


def calyx_devices():
    return _usb_devices(CALYX_VENDOR)


def quectel_devices():
    return _usb_devices(QUECTEL_VENDOR)


def blades():
    """Plugged-in blades with their role from the settings."""
    roles = settings()["blades"]
    out = []
    for b in C.list_blades():
        b["role"] = roles.get(b["serial"], "")
        out.append(b)
    return out


def blade_for(name):
    """The serial a tool should open: the decode service and the SDR scans use the decode blade, DF the DF blade.
    None = the first blade (one blade plugged in, or no roles set)."""
    roles = settings()["blades"]
    want = "df" if name == "df" else "decode"
    present = {b["serial"] for b in C.list_blades()}
    for serial, role in roles.items():
        if role == want and (serial in present or not present):
            return serial
    return None


def uses_blade(name):
    if name in ("df", "decode"):
        return True
    spec = WD.TOOLBYK.get(name) if WD else None
    return bool(spec and spec.get("sdr"))


def blade_conflict(sup, name):
    """Another running tool holding the blade this one would open -> its name, else None."""
    arr = array_conflict(sup, name)
    if arr or name in ARRAY_JOBS:
        return arr
    if not uses_blade(name):
        return None
    mine = blade_for(name)
    n_blades = len(C.list_blades())
    for other in list(sup.procs):
        if other == name or not sup.running(other) or not uses_blade(other):
            continue
        theirs = blade_for(other)
        if mine == theirs or (mine is None and theirs is None) or n_blades <= 1:
            return other
    return None


# ------------------------------------------------------------------------------------------------ modem slots
def slot_device(slot):
    """The USB position for a Calyx slot: the bound one from the settings, else 1st / 2nd Calyx plugged in."""
    s = settings()["modems"].get(slot, {})
    devs = [d["usb"] for d in calyx_devices()]
    if s.get("usb") and (s["usb"] in devs or not devs):
        return s["usb"]
    # bound to a socket with no Calyx in it now (plugged into another socket): use a free one instead of
    # failing for ever with "No modem AT port found" (the scan's port lock stops two scans sharing one modem)
    mods = settings()["modems"]
    taken = {(mods.get(o) or {}).get("usb") for o in ("calyx1", "calyx2") if o != slot} - {"", None}
    if taken:                                            # the other slot is bound to one: use what is left
        free = [d for d in devs if d not in taken]
        return free[0] if free else ""
    i = {"calyx1": 0, "calyx2": 1}.get(slot, 0)
    return devs[i] if i < len(devs) else ""


def slot_cmd(slot):
    """-> (cmd, error) for a modem slot's job (job name 'm_<slot>')."""
    s = settings()["modems"].get(slot) or {}
    role = s.get("role") or ""
    if slot == "quectel":
        if role not in QUECTEL_ROLES:
            return None, "the Quectel has no role set"
        uk = s.get("uk", True) and settings()["region"].get("uk", True)
        return [sys.executable, "quectel_scan.py", "--loop"] + QUECTEL_ROLES[role][1] + (["--uk"] if uk else []), None
    if role not in CALYX_ROLES:
        return None, "%s has no role set" % slot
    usb = slot_device(slot)
    if not usb and len(calyx_devices()) >= 1:
        other = "Calyx 2" if slot == "calyx1" else "Calyx 1"
        return None, "no free Calyx on the USB - the one plugged in is used by %s" % other
    auto = [] if s.get("usb") else ["--usb-auto"]          # not bound by you: the scan may move to another Calyx
    return [sys.executable, "modem_scan.py", "--loop"] + CALYX_ROLES[role][1] + (["--usb", usb] + auto if usb else []), None


def decode_cmd():
    d = settings()["decode"]
    cmd = [sys.executable, "decode_service.py", "--gain", str(d.get("gain") or 30),
           "--full-every", str(d.get("full_every_s") or 10), "--lost-after", str(d.get("lost_after") or 3),
           "--gsm-full-secs", str(d.get("gsm_full_secs") or 2.3)]
    if d.get("dual"):
        cmd.append("--dual")
    return cmd, None


def region_default(sup, name, dflt):
    """-> (default flags, error) for a scan tool started with an empty box. In the UK: the tool's own default.
    Elsewhere: 4G scans the EARFCNs the modems hear, 5G the bands they hear (else every band), 2G both bands,
    3G the UARFCNs the modems hear (else bands I II IV V VIII)."""
    if settings()["region"].get("uk", True):
        return dflt, None
    if name == "lte":
        ch = sorted({r["chan"] for r in cells_rows(sup, light=True) if r["tech"] == "LTE"})
        if not ch:
            return None, ("outside the UK the 4G scan needs channels: type EARFCNs in its box, or run a 4G modem "
                          "first so it can use what the modem hears")
        return ["--earfcn"] + [str(c) for c in ch], None
    if name == "nr":
        bands = set()
        for r in cells_rows(sup, light=True):
            b = str(r.get("band") or "").split()[-1:] if r["tech"] == "NR" else []
            if b and b[0] not in ("?", ""):
                bands.add(b[0] if b[0].startswith("n") else "n" + b[0])
        try:
            import nr_decode as N
            known = set(N.BANDS)
        except Exception:                                    # noqa: BLE001
            known = set()
        bands = sorted(b for b in bands if b in known) or sorted(known)
        return (["--bands"] + bands) if bands else None, None
    if name == "gsm":
        return ["--band", "all"], None
    if name == "umts":
        ch = sorted({r["chan"] for r in cells_rows(sup, light=True) if r["tech"] == "UMTS"})
        return (["--uarfcn"] + [str(c) for c in ch]) if ch else ["--bands", "I", "II", "IV", "V", "VIII"], None
    return dflt, None


def extra_jobs():
    return ["m_" + s for s in SLOTS] + ["decode"] + list(ARRAY_JOBS)


def spec_extra(sup, name):
    """Commands for the jobs this module adds; (None, None) for anything else."""
    if name.startswith("m_") and name[2:] in SLOTS:
        return slot_cmd(name[2:])
    if name == "decode":
        return decode_cmd()
    if name in ARRAY_JOBS:
        return array_cmd(name)
    return None, None


def df_gain_args(sup, cmd):
    """A learned starting gain for DF (this cell's last good gain, or the modem power through the band model)."""
    if "--gain" in cmd or not settings()["df"].get("use_learned_gain", True):
        return []
    tech = chan = cid = None
    try:
        if sup.df_mode == "freq" and sup.freq_target:
            f = sup.freq_target
            tech, chan, cid = f["tech"], int(f["chan"]), f.get("id")
        elif sup.df_mode in ("auto", "manual"):
            t = DB.read_target(sup.df_target_path()) or {}
            if t.get("earfcn") is not None:
                tech, chan, cid = "LTE", int(t["earfcn"]), t.get("pci")
    except (TypeError, ValueError):
        return []
    if tech is None:
        return []
    dbm = None
    for c in cells_rows(sup, light=True):
        if c["tech"] == tech and c["chan"] == chan and (cid is None or c["id"] == cid):
            dbm = c.get("rsrp")
            break
    g, how = G.suggest(tech, chan, cid, dbm)
    if g is None:
        return []
    sup.df_gain_note = "%g dB (%s)" % (g, how)
    return ["--gain", "%g" % g]


# ------------------------------------------------------------------------------- modem box (Pi running pi_agent)
REMOTE = {"ok": False, "status": None, "t_ok": 0.0, "err": "", "offset_s": None, "target_mtime": None,
          "offsets": None, "rtt_ms": None, "addr": None}
PI_FILES = ("modem_cells.csv", "modem5g_cells.csv")


def pi_on():
    return bool(settings()["pi"].get("enabled"))


PI_ADDR = [None]          # the modem box's IP once found (looked up again when it stops answering)
PI_NAMES = ("fbs-pi.local", "fbs-pi", "10.1.0.52")


def _pi_find():
    """Find the modem box without being told where it is: the address in Settings first, then its usual names
    (fbs-pi.local over mDNS, fbs-pi, 10.1.0.52), then avahi. -> its IP, or None. Each candidate must answer as a
    pi_agent, so another machine with the name is not taken."""
    import socket
    import subprocess
    import urllib.request
    cfg = settings()["pi"]
    port = int(cfg.get("port") or 8010)
    names = [cfg.get("host")] + list(PI_NAMES)
    try:
        out = subprocess.run(["avahi-resolve", "-4", "-n", "fbs-pi.local"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, text=True, timeout=4).stdout.split()
        if len(out) >= 2:
            names.append(out[1])
    except (OSError, subprocess.SubprocessError):
        pass
    tried = set()
    for n in names:
        if not n:
            continue
        try:
            ips = [ai[4][0] for ai in socket.getaddrinfo(n, port, socket.AF_INET, socket.SOCK_STREAM)]
        except OSError:
            continue
        for ip in ips:
            if ip in tried or ip.startswith("127."):
                continue
            tried.add(ip)
            try:
                with urllib.request.urlopen("http://%s:%d/agent/status" % (ip, port), timeout=1.5) as r:
                    if "agent" in json.loads(r.read().decode()):
                        return ip
            except Exception:                            # noqa: BLE001
                continue
    return None


def _pi(path, body=None, timeout=4.0):
    import urllib.request
    cfg = settings()["pi"]
    if not PI_ADDR[0]:
        PI_ADDR[0] = _pi_find()
        if not PI_ADDR[0]:
            raise OSError("modem box not found (tried %s)" % ", ".join(
                x for x in dict.fromkeys([cfg.get("host")] + list(PI_NAMES)) if x))
        REMOTE["addr"] = PI_ADDR[0]
    url = "http://%s:%s/agent/%s" % (PI_ADDR[0], int(cfg.get("port") or 8010), path)
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def pi_sync_once():
    """Pull the Pi's status, the new lines of its modem CSVs (appended to ours) and its DF pick."""
    cfg = settings()["pi"]
    t0 = time.time()
    st = _pi("status")
    t1 = time.time()
    REMOTE.update(status=st, ok=True, t_ok=t1, err="", rtt_ms=round((t1 - t0) * 1000),
                  offset_s=round(st.get("time", t1) - (t0 + t1) / 2, 2))
    if REMOTE["offsets"] is None:                        # where we got to last time (survives a restart)
        saved = _read_json(fpath("pi_sync.json"), {})
        REMOTE["offsets"] = saved.get("offsets", {}) if saved.get("host") == cfg.get("host") else {}
    for name in PI_FILES:
        off = REMOTE["offsets"].get(name, -1)
        for _ in range(8):
            ch = _pi("file?name=%s&offset=%d" % (name, off))
            if ch.get("missing"):
                break
            local = fpath(name)
            new = not os.path.exists(local) or os.path.getsize(local) == 0
            if ch.get("data") or new:
                with open(local, "a") as fh:
                    if new and ch.get("header"):
                        fh.write(ch["header"] + "\n")
                    fh.write(ch.get("data") or "")
            off = ch["next"]
            if off >= ch["size"] or not ch.get("data"):
                break
        REMOTE["offsets"][name] = off
    _write_json(fpath("pi_sync.json"), {"host": cfg.get("host"), "offsets": REMOTE["offsets"], "t": time.time()})
    tg = _pi("target")
    if tg.get("mtime") and tg["mtime"] != REMOTE["target_mtime"] and tg.get("text"):
        tmp = fpath("df_target.json") + ".tmp"
        with open(tmp, "w") as fh:
            fh.write(tg["text"])
        os.replace(tmp, fpath("df_target.json"))
        REMOTE["target_mtime"] = tg["mtime"]
    _CELL_CACHE["t"] = 0


def pi_state():
    st = REMOTE.get("status") or {}
    age = time.time() - REMOTE["t_ok"] if REMOTE["t_ok"] else None
    return {"enabled": pi_on(), "host": settings()["pi"].get("host"), "port": settings()["pi"].get("port"),
            "ok": REMOTE["ok"] and age is not None and age < 10, "age_s": round(age) if age is not None else None,
            "err": REMOTE["err"], "offset_s": REMOTE["offset_s"], "rtt_ms": REMOTE["rtt_ms"],
            "pi_host": st.get("host"), "pi_temp": st.get("temp"), "pi_load": (st.get("load") or [None])[0],
            "pi_uptime": st.get("uptime"), "pi_auto": st.get("auto") or [], "addr": REMOTE.get("addr")}


def _remote_modems():
    st = REMOTE.get("status") or {}
    m = st.get("modems") or {"slots": [], "calyx": [], "quectel": []}
    ps = pi_state()
    for x in m.get("slots", []):
        x["where"] = ps["pi_host"] or ps["host"]
        if not ps["ok"]:
            x["error"] = "modem box not reachable (%s) - last heard %s s ago" % (ps["err"] or "no answer",
                                                                                  ps["age_s"])
    if not m.get("slots"):
        m["slots"] = [{"slot": sl, "label": {"calyx1": "Calyx 1", "calyx2": "Calyx 2", "quectel": "Quectel RG255C"}[sl],
                       "role": "", "roles": [], "running": False, "present": False, "where": ps["host"],
                       "error": "waiting for the modem box %s (%s)" % (ps["host"], ps["err"] or "connecting")}
                      for sl in SLOTS]
    m["pi"] = ps
    return m


def modems_state(sup):
    if pi_on():
        return _remote_modems()
    s = settings()["modems"]
    jobs = sup.status()
    cal = calyx_devices()
    out = []
    for slot in SLOTS:
        cfg = s.get(slot) or {}
        name = "m_" + slot
        j = jobs.get(name) or {}
        dev = slot_device(slot) if slot != "quectel" else ((quectel_devices() or [{}])[0].get("usb") or "")
        roles = QUECTEL_ROLES if slot == "quectel" else CALYX_ROLES
        cmd, err = slot_cmd(slot)
        last = ""
        for ln in reversed(DB.tail(os.path.join(sup.logdir, "%s.log" % name), 60)):
            ln = _ANSI.sub("", ln).strip()
            if ln and not ln.startswith("==="):
                last = ln[:200]
                break
        out.append({"slot": slot, "label": {"calyx1": "Calyx 1", "calyx2": "Calyx 2", "quectel": "Quectel RG255C"}[slot],
                    "role": cfg.get("role") or "", "roles": [[k, v[0]] for k, v in roles.items()],
                    "usb": dev, "bound": cfg.get("usb") or "", "uk": cfg.get("uk", True),
                    "present": bool(dev) if slot != "quectel" else bool(quectel_devices()),
                    "running": bool(j.get("running")), "uptime": j.get("uptime"), "cpu": j.get("cpu"),
                    "cpu_tree": j.get("cpu_tree"), "exit": j.get("exit"),
                    "cmd": " ".join(os.path.basename(x) if i == 0 else x for i, x in enumerate(cmd or [])),
                    "error": err, "last": last})
    return {"slots": out, "calyx": cal, "quectel": quectel_devices()}


# ------------------------------------------------------------------------------------------------------ cells
def _quectel_lte(path, fresh_s):
    """4G rows the Quectel wrote into modem5g_cells.csv (rat LTE) - same shape as DB.modem_cells."""
    now, out = time.time(), {}
    for line in DB.tail(path, 4000):
        f = line.strip().split(",")
        if len(f) < 17 or f[2] != "LTE":
            continue
        try:
            earfcn, pci = int(f[3]), int(f[6])
            rsrp = int(f[11]) if f[11] else None
        except ValueError:
            continue
        e = DB._epoch(f[0])
        if fresh_s is not None and (e is None or e < now - fresh_s):
            continue
        out[(earfcn, pci)] = {"earfcn": earfcn, "pci": pci, "plmn": f[8], "operator": f[7], "tac": f[9],
                              "cell_id": f[10] or None, "level": rsrp, "rsrq": f[12], "t": e,
                              "seen": time.strftime("%H:%M:%S", time.localtime(e)) if e else ""}
    return list(out.values())


_CELL_CACHE = {"t": 0.0, "rows": []}
TSEEN = {}                                               # target id -> when a cell matching it was last heard


def _ident_text(tech, x):
    if not x:
        return ""
    if tech == "LTE":
        return "Cell ID %s eNB %s/%s TAC %s %s" % (x.get("cell_id"), x.get("enb"), x.get("sector"), x.get("tac"),
                                                   x.get("operator") or "")
    if tech == "NR":
        return "NCI %s TAC %s %s" % (x.get("nci"), x.get("tac"), x.get("operator") or "")
    if tech == "UMTS":
        return "Cell ID %s (RNC %s C-ID %s) LAC %s %s" % (x.get("cell_id"), x.get("rnc"), x.get("cid"), x.get("lac"),
                                                          x.get("operator") or "")
    return "Cell ID %s LAC %s %s" % (x.get("cid"), x.get("lac"), x.get("operator") or "")


# 3G downlink bands: (first UARFCN, last UARFCN, offset MHz, band) - F = offset + UARFCN / 5
UMTS_DL = ((10562, 10838, 0, "I"), (9662, 9938, 0, "II"), (1162, 1513, 1575, "III"), (1537, 1738, 1805, "IV"),
           (4357, 4458, 0, "V"), (2937, 3088, 340, "VIII"), (712, 763, 735, "XIX"))


def umts_band(chan):
    for lo, hi, off, b in UMTS_DL:
        if lo <= chan <= hi:
            return b, off + chan / 5.0
    return None, None


def _mhz(tech, chan):
    if tech == "UMTS":
        try:
            return umts_band(int(chan))[1]
        except (TypeError, ValueError):
            return None
    try:
        if tech == "LTE":
            import lte_decode as L
            return L.earfcn_to_mhz(int(chan))
        import df_blade as D
        return D.gsm_arfcn_to_mhz(int(chan)) if tech == "GSM" else D.nr_arfcn_to_mhz(int(chan))
    except Exception:                                    # noqa: BLE001
        return None


def cells_rows(sup, light=False):
    """Every cell the modems hear now (2G, 4G, 5G) plus the ones the decode service found, one row each."""
    if light and time.time() - _CELL_CACHE["t"] < 3:
        return _CELL_CACHE["rows"]
    rows = {}

    def put(tech, chan, cid, **kw):
        key = "%s:%s:%s" % (tech, chan, cid)
        r = rows.get(key)
        if r is None:
            r = rows[key] = {"key": key, "tech": tech, "chan": chan, "id": cid, "operator": "", "cell_id": None,
                             "tac": "", "rsrp": None, "rsrq": "", "seen": "", "t": None, "source": ""}
        lvl = kw.pop("rsrp", None)
        src = kw.pop("source", "")
        t = kw.pop("t", None)
        if lvl is not None and (r["rsrp"] is None or (t or 0) >= (r["t"] or 0)):
            r["rsrp"] = lvl
        if t and (r["t"] or 0) < t:
            r["t"] = t
            r["seen"] = time.strftime("%H:%M:%S", time.localtime(t))
        r["source"] = ", ".join(sorted(set(filter(None, r["source"].split(", ") + [src]))))
        for k, v in kw.items():
            if v not in (None, "") and r.get(k) in (None, ""):
                r[k] = v
        return r

    for m in DB.modem_cells(fpath("modem_cells.csv"), fresh_s=90):
        put("LTE", m["earfcn"], m["pci"], operator=DB.operator_of(m["plmn"]), plmn=m["plmn"], cell_id=m["cell_id"],
            rsrp=m["level"], rsrq=m["rsrq"], t=_seen_epoch(m.get("seen")), source="Calyx")
    for g in DB.modem_gsm_cells(fpath("modem_cells.csv"), fresh_s=90):
        put("GSM", g["arfcn"], g["bsic"], operator=DB.operator_of(g["plmn"]), plmn=g["plmn"], cell_id=g["cell_id"],
            tac=g["lac"], rsrp=g["level"], t=_seen_epoch(g.get("seen")), source="Calyx")
    for u in DB.modem_umts_cells(fpath("modem_cells.csv"), fresh_s=90):
        put("UMTS", u["arfcn"], u["bsic"], operator=DB.operator_of(u["plmn"]), plmn=u["plmn"],
            cell_id=u["cell_id"], tac=u["lac"], rsrp=u["level"], t=_seen_epoch(u.get("seen")), source="Calyx")
    for n in DB.modem_nr_cells(fpath("modem5g_cells.csv"), fresh_s=400):
        put("NR", n["arfcn"], n["pci"], operator=n["operator"], band=n["band"], cell_id=n["cell_id"], tac=n["tac"],
            rsrp=n["rsrp"], rsrq=n["rsrq"], t=_seen_epoch(n.get("seen")), source="Quectel")
    for q in _quectel_lte(fpath("modem5g_cells.csv"), 400):
        put("LTE", q["earfcn"], q["pci"], operator=q["operator"] or DB.operator_of(q["plmn"]), cell_id=q["cell_id"],
            tac=q["tac"], rsrp=q["level"], rsrq=q["rsrq"], t=q["t"], source="Quectel")
    sdr = DB.sdr_cells(fpath("lte_cells.csv"), since=sup.t0)
    for (ua, psc), u in DB.sdr_umts_cells(fpath("umts_cells.csv"), since=sup.t0).items():
        try:
            lvl = float(u.get("rscp_dbfs") or "")
        except ValueError:
            lvl = None
        cid = u.get("cell_id") or ""
        put("UMTS", ua, psc, operator=u.get("operator") or "", plmn=(u.get("mcc") or "") + (u.get("mnc") or ""),
            cell_id=int(cid) if cid.isdigit() else None, tac=u.get("lac") or "", t=u.get("_t"),
            source="SDR 3G scan", sdr_dbfs=lvl, ecio=u.get("ecio") or "")
    dec = decode_status()
    watch = {_wkey(e) for e in read_watch()["entries"]}
    for d in dec.get("rows", []):
        if d.get("id") is None:
            continue
        r = put(d["tech"], d["chan"], d["id"], source="SDR decode", t=d.get("last_seen"))
        x = d.get("ident") or {}
        r.setdefault("operator", "")
        if not r["operator"]:
            r["operator"] = x.get("operator") or ""
    df_key = df_cell_key(sup)
    targets = read_targets()
    model = None
    if not light:
        model = G.model()
    for r in rows.values():
        tech, chan, cid = r["tech"], r["chan"], r["id"]
        r["band"] = r.get("band") or (("3G B%s" % (umts_band(chan)[0] or "?")) if tech == "UMTS"
                                      else G.band_of(tech, chan))
        mhz = _mhz(tech, chan)
        r["mhz"] = round(mhz, 2) if mhz else None
        s = sdr.get((chan, cid)) if tech == "LTE" else None
        if tech == "UMTS" and "SDR 3G scan" in r["source"]:
            s = {"cell_id": r["cell_id"], "operator": r["operator"]}
        r["sdr"] = bool(s)
        dk = "%s:%s:%s" % (tech, chan, cid)
        d = next((x for x in dec.get("rows", []) if x.get("key") == dk), None)
        r["watched"] = dk in watch or ("%s:%s" % (tech, chan)) in watch
        r["decode"] = (d or {}).get("status") or ("watching" if r["watched"] else "")
        r["identity"] = _ident_text(tech, (d or {}).get("ident")) or (
            "Cell ID %s %s" % (s.get("cell_id"), s.get("operator") or "") if s else "")
        if d and d.get("ident"):
            x = d["ident"]
            r["cell_id"] = r["cell_id"] or x.get("cell_id") or x.get("cid") or x.get("nci")
            r["tac"] = r["tac"] or x.get("tac") or x.get("lac") or ""
        r["alerts"] = len([a for a in dec.get("alerts", []) if a.get("key") == dk])
        r["df"] = dk == df_key
        m = match_targets(r, targets)
        for t in m:
            if r["t"] and r["t"] > TSEEN.get(t["id"], 0):
                TSEEN[t["id"]] = r["t"]
        r["target"] = ", ".join(t.get("label") or t["id"] for t in m)
        r["target_ids"] = [t["id"] for t in m]
        if model is not None and tech != "UMTS":
            g, how = G.suggest(tech, chan, cid, r["rsrp"], _model=model)
            r["start_gain"] = g
            r["start_gain_how"] = how or ""
        r["age_s"] = round(time.time() - r["t"]) if r["t"] else None
    out = sorted(rows.values(), key=lambda r: ({"GSM": 0, "UMTS": 1, "LTE": 2, "NR": 3}[r["tech"]], r["chan"], r["id"]))
    _CELL_CACHE.update(t=time.time(), rows=out)
    return out


def _seen_epoch(hms):
    """'HH:MM:SS' (local, today) -> epoch."""
    if not hms:
        return None
    try:
        h, m, s = (int(x) for x in hms.split(":"))
    except ValueError:
        return None
    lt = time.localtime()
    e = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, s, 0, 0, -1))
    return e - 86400 if e > time.time() + 60 else e


def df_cell_key(sup):
    try:
        if sup.df_mode == "freq" and sup.freq_target:
            f = sup.freq_target
            return "%s:%s:%s" % (f["tech"], f["chan"], f.get("id"))
        if sup.df_mode == "wifi":
            return None
        t = DB.read_target(sup.df_target_path()) or {}
        if t.get("earfcn") is not None:
            return "LTE:%s:%s" % (t["earfcn"], t.get("pci"))
    except Exception:                                    # noqa: BLE001
        return None
    return None


# ----------------------------------------------------------------------------------------------- decode service
def read_watch():
    w = _read_json(fpath("decode_watch.json"), {})
    w.setdefault("entries", [])
    w.setdefault("settings", {})
    return w


def _wkey(e):
    return "%s:%s" % (e.get("tech"), e.get("chan")) + ("" if e.get("id") in (None, "") else ":%s" % e["id"])


def decode_status(raw=False):
    """The decode service's last status. Its rows are kept only for cells still on the decode list (the cell, or
    its whole channel): a cell you removed or cleared from Decode stops showing as "SDR decoded" straight away,
    even while the service is stopped and its status file still holds the old row."""
    s = _read_json(fpath("decode_status.json"), {})
    if s and s.get("running") and time.time() - s.get("t", 0) > 60:
        s["stale"] = True
    if s and not raw and s.get("rows"):
        watch = {_wkey(e) for e in read_watch()["entries"]}
        s["rows"] = [r for r in s["rows"] if r.get("key") in watch or
                     "%s:%s" % (r.get("tech"), r.get("chan")) in watch]
    return s


def decode_log(n=1500):
    out = []
    lines = DB.tail(fpath("decode_log.csv"), n + 1)
    for line in lines:
        f = line.rstrip("\n").split(",")
        if len(f) < 14 or f[0] == "utc":
            continue
        out.append({"utc": f[0][11:19] if len(f[0]) >= 19 else f[0], "kind": f[1], "unit": f[2], "visit": f[3],
                    "how": f[4], "took_s": f[5], "record_s": f[6], "check_s": f[7], "decode_s": f[8], "gain": f[9],
                    "level": f[10], "restart": f[11], "heard": f[12], "result": f[13],
                    "air_s": f[14] if len(f) > 14 else "", "msps": f[15] if len(f) > 15 else "",
                    "samples": f[16] if len(f) > 16 else "", "captures": f[17] if len(f) > 17 else "",
                    "radio_s": f[18] if len(f) > 18 else "", "proc_s": f[19] if len(f) > 19 else ""})
    return out[::-1]


def _parse_cell(tech, chan, cid):
    tech = str(tech or "").upper().replace("4G", "LTE").replace("5G", "NR").replace("2G", "GSM").replace("3G", "UMTS")
    if tech not in ("LTE", "NR", "GSM", "UMTS"):
        return None, "pick 2G, 3G, 4G or 5G"
    try:
        chan = int(str(chan).strip())
    except (TypeError, ValueError):
        return None, "need a channel number (EARFCN / NR-ARFCN / ARFCN)"
    if cid in (None, "", "all", "*"):
        cid = None
    else:
        try:
            cid = int(str(cid).strip())
        except ValueError:
            return None, "the PCI / BSIC / PSC must be a number (or blank for every cell on the channel)"
    if _mhz(tech, chan) is None:
        return None, "%s channel %s is not a known downlink channel" % (tech, chan)
    return {"tech": tech, "chan": chan, "id": cid}, None


def decode_action(sup, b):
    """Watch-list changes from the page: add / remove / clear / enable / settings / start / stop."""
    act = b.get("action")
    with _LOCK:
        w = read_watch()
        msg = ""
        if act == "add":
            added = []
            for e in b.get("entries") or [b]:
                cell, err = _parse_cell(e.get("tech"), e.get("chan"), e.get("id"))
                if err:
                    return err
                k = _wkey(cell)
                cell.update(label=str(e.get("label") or "")[:60], modem_dbm=e.get("modem_dbm"), added=time.time(),
                            source=e.get("source") or "dashboard", expect=e.get("expect") or None)
                old = [x for x in w["entries"] if _wkey(x) == k]
                if old:                                       # already watched: update what it should be
                    if e.get("expect") or e.get("label"):
                        old[0].update({kk: cell[kk] for kk in ("expect", "label") if cell[kk]})
                        added.append(k + " (updated)")
                    continue
                w["entries"].append(cell)
                added.append(k)
            msg = "watching %s" % (", ".join(added) if added else "(already in the list)")
        elif act == "remove":
            keys = set(b.get("keys") or [b.get("key")])
            w["entries"] = [e for e in w["entries"] if _wkey(e) not in keys]
            msg = "removed %s" % ", ".join(sorted(k for k in keys if k))
        elif act == "enable":
            for e in w["entries"]:
                if _wkey(e) == b.get("key"):
                    e["enabled"] = bool(b.get("on"))
            msg = "updated"
        elif act == "clear":
            w["entries"] = []
            msg = "watch list cleared"
        elif act == "clear_alerts":
            s = decode_status(raw=True)
            if s:
                s["alerts"] = []
                _write_json(fpath("decode_status.json"), s)
            msg = "alerts cleared (new ones still arrive)"
        elif act == "clear_log":
            try:
                open(fpath("decode_log.csv"), "w").close()
            except OSError:
                pass
            msg = "visit log cleared"
        elif act == "settings":
            st = {}
            for k, cast in (("full_every_s", float), ("lost_after", int), ("gsm_full_secs", float), ("gain", float)):
                if b.get(k) not in (None, ""):
                    try:
                        st[k] = cast(b[k])
                    except (TypeError, ValueError):
                        return "%s must be a number" % k
            if "dual" in b:
                st["dual"] = bool(b["dual"])
            save_settings({"decode": st})
            w["settings"].update({k: v for k, v in st.items() if k in ("full_every_s", "lost_after", "gsm_full_secs")})
            msg = "decode settings saved" + (" - restart the service for gain / both-antennas" if
                                            ("gain" in st or "dual" in st) and sup.running("decode") else "")
        elif act in ("start", "stop", "restart"):
            pass
        else:
            return "unknown action"
        if act not in ("start", "stop", "restart", "clear_alerts", "clear_log"):
            _write_json(fpath("decode_watch.json"), w)
    if act == "stop":
        return sup.stop("decode")
    if act == "restart" and sup.running("decode"):
        sup.stop("decode")
    if act in ("start", "restart") or (act == "add" and not sup.running("decode") and b.get("autostart", True)):
        r = sup.start("decode")
        msg = (msg + "; " if msg else "") + r
    return msg


def decode_state(sup):
    s = decode_status()
    w = read_watch()
    return {"status": s, "watch": w, "log": decode_log(), "running": sup.running("decode"),
            "settings": settings()["decode"], "blade": blade_for("decode")}


# ---------------------------------------------------------------------------------------------------- targets
def read_targets():
    return _read_json(fpath("targets.json"), {}).get("targets", [])


_ID = [0]


def _norm_target(t, source):
    def num(v):
        if v in (None, ""):
            return None
        try:
            return int(str(v).strip())
        except ValueError:
            return None
    tech = _TECH_WORDS.get(str(t.get("tech") or "").upper(), "")
    _ID[0] += 1
    out = {"id": str(t.get("id") or "t%d%03d" % (int(time.time() * 1000 % 1e10), _ID[0] % 1000)),
           "tech": tech,
           "chan": num(t.get("chan")), "cid": num(t.get("cid", t.get("pci", t.get("bsic")))),
           "cell_id": num(t.get("cell_id")), "tac": num(t.get("tac", t.get("lac"))),
           "operator": str(t.get("operator") or "").strip()[:30], "label": str(t.get("label") or "")[:60],
           "note": str(t.get("note") or "")[:200], "auto_decode": bool(t.get("auto_decode")),
           "auto_df": bool(t.get("auto_df")), "priority": num(t.get("priority")) or 0,
           "source": t.get("source") or source, "added": t.get("added") or time.time()}
    if out["chan"] is None and out["cell_id"] is None and out["tac"] is None and not out["operator"]:
        return None, "give at least a channel, Cell ID, TAC / LAC or operator"
    return out, None


def match_targets(cell, targets):
    hits = []
    for t in targets:
        if t.get("tech") and t["tech"] != cell["tech"]:
            continue
        if t.get("chan") is not None and t["chan"] != cell["chan"]:
            continue
        if t.get("cid") is not None and t["cid"] != cell["id"]:
            continue
        if t.get("cell_id") is not None and str(t["cell_id"]) != str(cell.get("cell_id") or ""):
            continue
        if t.get("tac") is not None and str(t["tac"]) != str(cell.get("tac") or ""):
            continue
        if t.get("operator") and t["operator"].lower() not in (cell.get("operator") or "").lower():
            continue
        hits.append(t)
    return hits


def targets_action(sup, b):
    """add / update / remove / clear / replace (the server API pushes its whole list with replace)."""
    act = b.get("action") or "add"
    with _LOCK:
        ts = read_targets()
        if act in ("add", "update"):
            items = b.get("targets") or [b.get("target") or b]
            n = 0
            for item in items:
                t, err = _norm_target(item, b.get("source") or "manual")
                if err:
                    return {"msg": err}
                ts = [x for x in ts if x["id"] != t["id"]] + [t]
                n += 1
            msg = "%d target(s) saved" % n
        elif act == "set":                                    # change some fields of one target
            old = next((x for x in ts if x["id"] == b.get("id")), None)
            if not old:
                return {"msg": "no such target"}
            t, err = _norm_target(dict(old, **(b.get("fields") or {})), old.get("source") or "manual")
            if err:
                return {"msg": err}
            t["added"] = old.get("added")
            ts = [t if x["id"] == t["id"] else x for x in ts]
            msg = "target %s saved" % (t.get("label") or t["id"])
        elif act == "remove":
            ids = set(b.get("ids") or [b.get("id")])
            ts = [x for x in ts if x["id"] not in ids]
            msg = "removed"
        elif act == "clear":
            src = b.get("source")
            ts = [x for x in ts if src and x.get("source") != src]
            msg = "targets cleared"
        elif act == "replace":
            src = b.get("source") or "server"
            keep = [x for x in ts if x.get("source") != src]
            new = []
            for item in b.get("targets") or []:
                t, err = _norm_target(item, src)
                if t:
                    new.append(t)
            ts = keep + new
            msg = "%d target(s) from %s" % (len(new), src)
            feeds = _read_json(fpath("targets.json"), {}).get("feeds", {})
            feeds[src] = {"t": time.time(), "n": len(new), "from": b.get("from") or ""}
        else:
            return {"msg": "unknown action"}
        doc = _read_json(fpath("targets.json"), {})
        if act == "replace":
            doc["feeds"] = feeds
        doc.update(targets=ts, updated=C.utc_iso())
        _write_json(fpath("targets.json"), doc)
    _CELL_CACHE["t"] = 0
    return {"msg": msg, "targets": ts}


def targets_state(sup):
    """Every target with what it matches now: heard?, which cells, best level, decode / DF / alerts."""
    rows = cells_rows(sup)
    dec = decode_status()
    alerts = dec.get("alerts") or []
    drows = {d.get("key"): d for d in dec.get("rows") or []}
    out = []
    now = time.time()
    for t in read_targets():
        hits = [r for r in rows if t["id"] in r.get("target_ids", [])]
        keys = [r["key"] for r in hits]
        best = max((r for r in hits if r.get("rsrp") is not None), key=lambda r: r["rsrp"], default=None)
        al = [a for a in alerts if a.get("key") in keys or any(a.get("key") == "%s:%s" % (r["tech"], r["chan"])
                                                                for r in hits)]
        dstat = sorted({r.get("decode") for r in hits if r.get("decode")})
        mism = [drows[k].get("mismatch") for k in keys if drows.get(k, {}).get("mismatch")]
        seen = TSEEN.get(t["id"])
        x = dict(t)
        x.update(heard=bool(hits), n_cells=len(hits), cells=", ".join(keys[:6]) + (" ..." if len(keys) > 6 else ""),
                 best_key=best["key"] if best else (keys[0] if keys else ""),
                 best_level=best["rsrp"] if best else None, by=", ".join(sorted({r["source"] for r in hits})),
                 last_heard=seen, ago_s=round(now - seen) if seen else None,
                 decode=", ".join(dstat), df=any(r.get("df") for r in hits), n_alerts=len(al),
                 last_alert=("%s: %s" % (al[-1]["kind"], al[-1]["text"])) if al else "",
                 mismatch="; ".join(mism))
        out.append(x)
    out.sort(key=lambda x: (not x["heard"], -(x.get("priority") or 0), x.get("label") or ""))
    doc = _read_json(fpath("targets.json"), {})
    feeds = [dict(v, source=k) for k, v in (doc.get("feeds") or {}).items()]
    srcs = {}
    for t in out:
        srcs[t.get("source") or "manual"] = srcs.get(t.get("source") or "manual", 0) + 1
    return {"targets": out, "rows": [r for r in rows if r.get("target_ids")], "feeds": feeds, "sources": srcs,
            "auto": AUTO["log"][::-1], "auto_enabled": settings()["auto"].get("enabled", True),
            "updated": doc.get("updated"), "heard": sum(1 for t in out if t["heard"]), "total": len(out)}


def target_now(sup, b):
    """Decode now / DF now for one target, with the same rules as the form."""
    t = next((x for x in read_targets() if x["id"] == b.get("id")), None)
    if not t:
        return {"msg": "no such target"}
    spec = {k: t.get(k) for k in ("tech", "chan", "cid", "cell_id", "tac", "operator", "label")}
    return spec_action(sup, {"to": "df" if b.get("what") == "df" else "decode", "specs": [spec],
                             "save_unheard": False})


# ------------------------------------------------------------------------------------- cell specs (one form)
_TECH_WORDS = {"2G": "GSM", "GSM": "GSM", "4G": "LTE", "LTE": "LTE", "5G": "NR", "NR": "NR",
               "3G": "UMTS", "UMTS": "UMTS", "WCDMA": "UMTS"}
_SPEC_KEYS = {"kind": "tech", "tech": "tech", "rat": "tech",
              "chan": "chan", "channel": "chan", "earfcn": "chan", "arfcn": "chan", "nrarfcn": "chan",
              "uarfcn": "chan", "pci": "cid", "bsic": "cid", "psc": "cid", "id": "cid",
              "cell": "cell_id", "cellid": "cell_id", "cell_id": "cell_id", "eci": "cell_id", "nci": "cell_id",
              "ci": "cell_id", "tac": "tac", "lac": "tac", "op": "operator", "operator": "operator",
              "net": "operator", "label": "label", "name": "label", "note": "label"}


def parse_specs(text, tech=""):
    """Lines like  '4G 6400 268'  or  '4G 6400 cell=30802306 tac=49920 op=O2 label=mast 1'  -> (specs, errors).
    Bare numbers are the channel then the PCI / BSIC; key=value (or key:value) gives anything else."""
    specs, errs = [], []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        sp, nums, words = {"tech": tech}, [], []
        m = re.search(r"\b(?:label|name|note)\s*[=:]\s*", line, re.I)    # a label takes the rest of the line
        if m:
            sp["label"] = line[m.end():].strip().strip('"')
            line = line[:m.start()]
        toks = re.findall(r'(\w+)\s*[=:]\s*("[^"]*"|\S+)|(\S+)', line.replace(",", " ").replace(";", " "))
        for k, v, bare in toks:
            if k:
                key = _SPEC_KEYS.get(k.lower().replace("-", "_"))
                if not key:
                    errs.append("line %d: don't know %r" % (n, k))
                    continue
                v = v.strip('"')
                sp[key] = _TECH_WORDS.get(v.upper(), v) if key == "tech" else v
            elif bare.upper() in _TECH_WORDS:
                sp["tech"] = _TECH_WORDS[bare.upper()]
            elif re.fullmatch(r"\d+", bare):
                nums.append(bare)
            else:
                words.append(bare)
        for key, v in zip(("chan", "cid"), nums):
            sp.setdefault(key, v)
        if words and not sp.get("label"):
            sp["label"] = " ".join(words)
        sp["_line"] = n
        specs.append(sp)
    return specs, errs


def _spec_expect(t):
    e = {k: t.get(k) for k in ("cell_id", "tac", "operator") if t.get(k) not in (None, "")}
    return e or None


def resolve_spec(sup, t, rows=None):
    """-> (cells, how). A spec with kind + channel + PCI/BSIC is used as it is; anything else is looked up in the
    cells the modems / SDR hear now (any of channel, Cell ID, TAC, operator)."""
    if t.get("tech") and t.get("chan") is not None and t.get("cid") is not None:
        return [{"tech": t["tech"], "chan": t["chan"], "id": t["cid"], "cell_id": t.get("cell_id"),
                 "operator": t.get("operator") or "", "rsrp": None}], "given"
    rows = cells_rows(sup, light=True) if rows is None else rows
    hits = [r for r in rows if match_targets(r, [t])]
    return hits, "heard"


def spec_action(sup, b):
    """One form for Decode, DF and Targets. b: {to: decode|df|target, tech, text (many lines) | specs [..],
    auto_decode, auto_df, save_unheard}."""
    to = b.get("to") or "decode"
    specs = list(b.get("specs") or [])
    perrs = []
    if b.get("text"):
        more, perrs = parse_specs(b["text"], b.get("tech") or "")
        specs += more
    if not specs:
        return {"msg": "; ".join(perrs) or "nothing to add - fill in the form or paste some lines", "ok": False}
    msgs, ok = list(perrs), 0
    norm = []
    for sp in specs:
        t, err = _norm_target(sp, b.get("source") or "manual")
        if err:
            msgs.append("line %s: %s" % (sp.get("_line", "-"), err))
            continue
        if t["chan"] is not None and t["tech"]:
            if _mhz(t["tech"], t["chan"]) is None:
                msgs.append("%s channel %s is not a downlink channel" % (t["tech"], t["chan"]))
                continue
        elif t["chan"] is not None:
            msgs.append("line %s: pick 2G / 3G / 4G / 5G for channel %s" % (sp.get("_line", "-"), t["chan"]))
            continue
        norm.append(t)
    if to == "target":
        for t in norm:
            t["auto_decode"] = bool(b.get("auto_decode", t.get("auto_decode")))
            t["auto_df"] = bool(b.get("auto_df", t.get("auto_df")))
        if norm:
            targets_action(sup, {"action": "add", "targets": norm, "source": b.get("source") or "manual"})
            msgs.insert(0, "%d target(s) saved" % len(norm))
        return {"msg": "; ".join(msgs), "ok": bool(norm)}
    rows = cells_rows(sup, light=True)
    unheard = []
    if to == "decode":
        entries = []
        for t in norm:
            if t["tech"] and t["chan"] is not None and t["cid"] is None and t["cell_id"] is None and t["tac"] is None:
                cells, how = [{"tech": t["tech"], "chan": t["chan"], "id": None}], "channel"   # every cell on it
            else:
                cells, how = resolve_spec(sup, t, rows)
            if not cells and t["tech"] and t["chan"] is not None:
                cells = [{"tech": t["tech"], "chan": t["chan"], "id": None}]          # every cell on the channel
                how = "channel"
                unheard.append(t)                                                     # .. and find it later
            elif not cells:
                unheard.append(t)
            for c in cells:
                entries.append({"tech": c["tech"], "chan": c["chan"], "id": c["id"], "label": t.get("label") or "",
                                "modem_dbm": c.get("rsrp"), "expect": _spec_expect(t),
                                "source": "form (%s)" % how})
        if entries:
            msgs.insert(0, decode_action(sup, {"action": "add", "entries": entries}))
            ok = len(entries)
    elif to == "df":
        if len(norm) > 1:
            msgs.append("DF follows one cell - used the first that is heard")
        for t in norm:
            cells, how = resolve_spec(sup, t, rows)
            if t["tech"] == "LTE":
                cells = [c for c in cells if c.get("id") is not None]
            if cells:
                r = max(cells, key=lambda r: r.get("rsrp") if r.get("rsrp") is not None else -999)
                msgs.insert(0, "DF on %s:%s:%s - %s" % (r["tech"], r["chan"], r["id"], df_cell(sup, r)))
                ok = 1
                break
            unheard.append(t)
        else:
            unheard = unheard[:1]
    if unheard and b.get("save_unheard", True):
        for t in unheard:
            t["auto_decode"] = to == "decode"
            t["auto_df"] = to == "df"
            t["label"] = t.get("label") or "from %s form" % to
        targets_action(sup, {"action": "add", "targets": unheard, "source": "manual"})
        msgs.append("%d not heard yet - saved as target(s) with auto-%s, they start when a modem hears them" % (
            len(unheard), "decode" if to == "decode" else "DF"))
    return {"msg": "; ".join(m for m in msgs if m) or "nothing done", "ok": bool(ok)}


AUTO = {"df_key": None, "log": []}


def _auto_note(text):
    AUTO["log"].append({"t": time.strftime("%H:%M:%S"), "text": text})
    del AUTO["log"][:-50]


def auto_tick(sup):
    """Targets with auto-decode go on the decode watch list; the first matched auto-DF target gets DF when DF is
    idle (never takes DF away from a cell you chose)."""
    if not settings()["auto"].get("enabled", True):
        return
    ts = [t for t in read_targets() if t.get("auto_decode") or t.get("auto_df")]
    if not ts:
        return
    rows = cells_rows(sup, light=True)
    watch = {_wkey(e) for e in read_watch()["entries"]}
    for t in sorted(ts, key=lambda t: -(t.get("priority") or 0)):
        hits = [r for r in rows if t["id"] in r.get("target_ids", [])]
        if not hits:
            continue
        if t.get("auto_decode"):
            for r in hits:
                if r["key"] not in watch:
                    m = decode_action(sup, {"action": "add", "tech": r["tech"], "chan": r["chan"], "id": r["id"],
                                            "label": t.get("label") or "target", "modem_dbm": r.get("rsrp"),
                                            "expect": _spec_expect(t), "source": "target %s" % t["id"]})
                    _auto_note("auto-decode %s (%s): %s" % (r["key"], t.get("label") or t["id"], m))
                    watch.add(r["key"])
        if t.get("auto_df") and not sup.running("df"):
            r = max(hits, key=lambda r: r.get("rsrp") or -999)
            msg = df_cell(sup, r)
            AUTO["df_key"] = r["key"]
            _auto_note("auto-DF %s (%s): %s" % (r["key"], t.get("label") or t["id"], msg))
            break


def df_cell(sup, r):
    if r["tech"] == "LTE":
        return sup.set_manual_target({"earfcn": r["chan"], "pci": r["id"], "cell_id": r.get("cell_id"),
                                      "operator": r.get("operator")})
    return sup.set_freq_target({"tech": r["tech"], "chan": r["chan"], "id": r["id"], "operator": r.get("operator"),
                                "cell_id": r.get("cell_id")})


WATCH = {"want": set(), "down": {}, "restarts": {}}       # jobs you started that should keep running
WATCHED = ("m_calyx1", "m_calyx2", "m_quectel", "decode")


def _track_wanted(sup):
    """Remember which modem / decode jobs were started (wanted) and which were stopped on purpose."""
    start0, stop0 = sup.start, sup.stop

    def start(name, *a, **k):
        r = start0(name, *a, **k)
        if name in WATCHED and sup.running(name):
            WATCH["want"].add(name)
        return r

    def stop(name, *a, **k):
        if not WATCH.get("healing"):
            WATCH["want"].discard(name)
        return stop0(name, *a, **k)
    sup.start, sup.stop = start, stop


def watchdog_tick(sup, now=None):
    """A wanted job that died is started again after 20 s; at most 6 times in 30 min, then left for you."""
    now = now or time.time()
    for name in sorted(WATCH["want"]):
        if name.startswith("m_") and pi_on():
            continue
        if sup.running(name):
            WATCH["down"].pop(name, None)
            continue
        t_down = WATCH["down"].setdefault(name, now)
        if now - t_down < 20:
            continue
        recent = [t for t in WATCH["restarts"].get(name, []) if now - t < 1800]
        if len(recent) >= 6 and now - recent[-1] < 300:
            # keeps stopping: slow down to one try every 5 min - but never give up for good (a modem that was
            # off the USB for a while used to stay stopped until someone noticed)
            if not WATCH.setdefault("slow", {}).get(name):
                WATCH["slow"][name] = True
                _auto_note("watchdog: %s keeps stopping - now trying again every 5 min (see its log)" % name)
            continue
        WATCH.setdefault("slow", {}).pop(name, None)
        WATCH["healing"] = True
        try:
            msg = sup.start(name)
        finally:
            WATCH["healing"] = False
        recent.append(now)
        WATCH["restarts"][name] = recent
        WATCH["down"].pop(name, None)
        _auto_note("watchdog: %s had stopped - restarted (%s)" % (name, msg))


def start_auto_thread(sup):
    _track_wanted(sup)

    def pi_loop():
        fails, last_look = 0, 0.0
        while True:
            if pi_on():
                try:
                    pi_sync_once()
                    fails = 0
                except Exception as e:                   # noqa: BLE001
                    REMOTE.update(ok=False, err=str(getattr(e, "reason", e))[:120])
                    fails += 1
                    if fails >= 2:
                        PI_ADDR[0] = None                # look for it again (new address after a replug)
                time.sleep(2)
            else:
                # not linked: if the modem box is on the network, link to it by itself - unless you turned the
                # link off on purpose in Settings
                if not settings()["pi"].get("manual_off") and time.time() - last_look > 15:
                    last_look = time.time()
                    ip = _pi_find()
                    if ip:
                        PI_ADDR[0] = REMOTE["addr"] = ip
                        save_settings({"pi": {"enabled": True}})
                        _auto_note("found the modem box at %s - linked to it" % ip)
                time.sleep(3)
    threading.Thread(target=pi_loop, daemon=True).start()

    def loop():
        while True:
            time.sleep(5)
            try:
                watchdog_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("watchdog error: %s" % e)
            try:
                auto_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("auto error: %s" % e)
            try:
                array_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("array error: %s" % e)
    threading.Thread(target=loop, daemon=True).start()


# ------------------------------------------------------------------------------------- 4-antenna array (3 blades)
# array_df.py (bearings) / array_check.py (check, splitter test) run with --control: their cable steps wait for the
# Array page's buttons (~/field/array_go.json) and they report what they are doing in ~/field/array_state.json.
# Nothing here runs unless you press a button there, and the jobs refuse to start with fewer than 3 blades, so the
# usual one-blade decode / DF are untouched. While a calibration needs blade A (the decode blade) to send its test
# signal, the decode is paused and started again right after.
ARRAY_JOBS = ("array", "array_check")
ARRAY = {"paused_decode": False, "mode": "check"}


def array_roles():
    return _read_json(fpath("array.json"), {})


def array_cmd(name):
    n = 3 if os.environ.get("FBS_ARRAY_SIM") else len(C.list_blades())
    if n < 3:
        return None, ("the array needs 3 blades plugged in (%d now) - the normal decode and DF are not affected" % n)
    r = array_roles()
    if not all(r.get(k) for k in "ABC"):
        return None, "pick blades A, B and C on the Array page first"
    a = settings()["array"]
    common = ["--control", "--gain", str(int(a.get("gain") or 30)), "--clock", a.get("clock") or "chain"]
    if os.environ.get("FBS_ARRAY_SIM"):                    # try the page without the blades: simulated array
        common.append("--sim")
    if name == "array_check":
        cmd = [sys.executable, "array_check.py", "--mhz", str(a.get("mhz") or 1842.5)] + common
        if ARRAY.get("mode") == "splitter":
            cmd.append("--splitter")
        return cmd, None
    flag = {"lte": ("--earfcn", "--pci"), "gsm": ("--arfcn", "--bsic"), "umts": ("--uarfcn", "--psc"),
            "nr": ("--nr-arfcn", "--pci")}.get(a.get("tech") or "lte")
    if flag is None or a.get("chan") in (None, "") or a.get("id") in (None, ""):
        return None, "give the array a target first (technology, channel and PCI / BSIC / PSC)"
    return [sys.executable, "array_df.py", flag[0], str(int(a["chan"])), flag[1], str(int(a["id"])),
            "--spacing", str(float(a.get("spacing") or 0.05)), "--geometry", a.get("geometry") or "square",
            "--method", a.get("method") or "music", "--average", str(int(a.get("average") or 3))] + common, None


def array_conflict(sup, name):
    """Blade clashes between the array (B, C, and A for a moment) and the one-blade tools -> the other job or None."""
    running = [j for j in ARRAY_JOBS if sup.running(j) and j != name]
    if name not in ARRAY_JOBS and not running:
        return None
    r = array_roles()
    bc = {r.get("B"), r.get("C")} - {None}
    if name in ARRAY_JOBS:
        if running:
            return running[0]
        for other in list(sup.procs):
            if other == name or not sup.running(other) or not uses_blade(other):
                continue
            theirs = blade_for(other)
            if other != "decode" and (theirs is None or theirs in bc):
                return other
        return None
    if not uses_blade(name):
        return None
    mine = blade_for(name)
    if name != "decode" and (mine is None or mine in bc):
        return running[0]
    return None


def _pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def array_state(sup):
    st = _read_json(fpath("array_state.json"), {})
    run = {j: sup.running(j) for j in ARRAY_JOBS}
    if st and not (any(run.values()) and _pid_alive(st.get("pid"))):
        st["stale"] = True                       # left over from a run that has ended
    live = _read_json(fpath("array_df_live.json"), {})
    return {"settings": settings()["array"], "roles": array_roles(), "blades": blades(),
            "n_blades": 3 if os.environ.get("FBS_ARRAY_SIM") else len(C.list_blades()), "running": run, "state": st, "live": live,
            "paused_decode": ARRAY["paused_decode"], "splitter": _read_json(fpath("splitter.json"), {}),
            "check": _read_json(fpath("array_check_last.json"), {}).get("checks") and {
                k: v for k, v in _read_json(fpath("array_check_last.json"), {}).items() if k != "captures"},
            "job": next((j for j in ARRAY_JOBS if run[j]), ARRAY.get("last_job", "array"))}


def array_tick(sup):
    """Pause the decode while a calibration needs blade A; start it again as soon as it does not."""
    st = _read_json(fpath("array_state.json"), {})
    need = (any(sup.running(j) for j in ARRAY_JOBS) and bool(st.get("needs_a")) and _pid_alive(st.get("pid")))
    if need:
        if sup.running("decode"):
            ARRAY["paused_decode"] = True
            sup.stop("decode")
            _auto_note("array calibration: decode paused (blade A sends the calibration signal)")
    elif ARRAY["paused_decode"]:
        ARRAY["paused_decode"] = False
        if not sup.running("decode"):
            _auto_note("array calibration done: decode started again (%s)" % sup.start("decode"))


def array_action(sup, b):
    act = b.get("action")
    if act == "save":
        keys = ("tech", "chan", "id", "mhz", "spacing", "geometry", "method", "average", "gain", "clock")
        patch = {k: b[k] for k in keys if k in b}
        for k in ("chan", "id", "average", "gain"):
            if patch.get(k) not in (None, ""):
                patch[k] = int(patch[k])
        for k in ("mhz", "spacing"):
            if patch.get(k) not in (None, ""):
                patch[k] = float(patch[k])
        save_settings({"array": patch})
        roles = {k: b[k] for k in "ABC" if b.get(k)}
        if roles:
            if len(set(roles.values())) < len(roles):
                return {"msg": "blades A, B and C must be three different blades"}
            cur = array_roles()
            cur.update(roles)
            cur.update({k: patch[k] for k in ("geometry", "spacing", "clock") if k in patch})
            _write_json(fpath("array.json"), cur)
        return {"msg": "array settings saved"}
    if act in ("start", "check", "splitter"):
        job = "array" if act == "start" else "array_check"
        ARRAY["mode"] = act
        ARRAY["last_job"] = job
        try:
            os.remove(fpath("array_go.json"))
        except OSError:
            pass
        return {"msg": sup.start(job)}
    if act == "stop":
        msgs = [sup.stop(j) for j in ARRAY_JOBS if sup.running(j)]
        array_tick(sup)
        return {"msg": "; ".join(msgs) or "the array is not running"}
    if act in ("go", "recal"):
        if not any(sup.running(j) for j in ARRAY_JOBS):
            return {"msg": "the array is not running"}
        _write_json(fpath("array_go.json"), {"step": b.get("step") if act == "go" else "recal",
                                             "answer": b.get("answer") or "ok", "t": time.time()})
        return {"msg": "ok" if act == "go" else "recalibrating: follow the steps"}
    return {"msg": "unknown array request"}


# ----------------------------------------------------------------------------------------------------- system
def _downsample(h, n=300):
    if len(h) <= n:
        return h
    step = len(h) / float(n)
    return [h[int(i * step)] for i in range(n)]


def jobs_with_tree(sup):
    jobs = sup.status()
    for name, j in jobs.items():
        if j.get("running") and j.get("pid"):
            t = MON.tree_cpu(j["pid"])
            if t:
                j["cpu_tree"] = t["cpu"]
                j["mem_mb"] = t["mem_mb"]
                j["nproc"] = t["n"]
                j["procs"] = t["procs"]
    return jobs


def system_state(sup, sort="cpu"):
    snap = MON.snapshot()
    try:
        du = shutil.disk_usage(field())
        disk = {"free_gb": round(du.free / 1e9, 1), "total_gb": round(du.total / 1e9, 1),
                "pct": round(100.0 * du.used / du.total)}
    except OSError:
        disk = None
    jobs = jobs_with_tree(sup)
    blade_busy = any(j.get("running") and uses_blade(k) for k, j in jobs.items())
    return {"snap": snap, "history": _downsample(MON.history()), "top": MON.top(80, sort), "jobs": jobs,
            "disk": disk, "blade_temp": WD.blade_temp(probe=not blade_busy) if WD else None,
            "blades": blades(), "sample_s": MON.sample_s}


def system_action(b):
    if "boost" in b:
        return sysmon.set_boost(bool(b["boost"]))
    if b.get("profile"):
        return sysmon.set_platform_profile(b["profile"])
    return "nothing to do"


# ------------------------------------------------------------------------------------------------------ files
def _list(pattern, n=200):
    out = []
    for p in sorted(glob.glob(pattern, recursive=True), key=lambda p: -os.path.getmtime(p))[:n]:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p):
            out.append({"name": os.path.basename(p), "mb": round(st.st_size / 1e6, 3),
                        "age": round(time.time() - st.st_mtime), "t": st.st_mtime})
    return out


FILE_KINDS = {"log": ("dashboard_logs", "*.log"), "iq": ("iq", "*.sigmf-*"), "csv": ("", "*.csv"),
              "pcap": ("pcap", "*.pcap*"), "json": ("", "*.json")}


def files_state(sup):
    f = field()
    out = {"pcaps": _list(os.path.join(f, "pcap", "*.pcap*")), "records": WD._records(f) if WD else [],
           "iq": _list(os.path.join(f, "iq", "*.sigmf-*")) + _list(os.path.join(f, "iq", "*.cf32")),
           "logs": _list(os.path.join(f, "dashboard_logs", "*.log")), "csv": _list(os.path.join(f, "*.csv")),
           "recording": dict(on=WD.REC["on"], label=WD.REC["label"], dir=os.path.basename(WD.REC["dir"] or ""),
                             rows=WD.REC["rows"], pcaps=len(WD.REC["pcaps"]), iq=len(WD.REC["iq"]),
                             started=WD.REC["started"]) if WD else {}}
    return out


def file_path(kind, name):
    """A file in one of the known folders, by its basename only (no path traversal)."""
    if kind not in FILE_KINDS:
        return None
    sub, pat = FILE_KINDS[kind]
    d = os.path.join(field(), sub) if sub else field()
    p = os.path.join(d, os.path.basename(name or ""))
    if not name or not os.path.isfile(p) or os.path.dirname(os.path.abspath(p)) != os.path.abspath(d):
        return None
    import fnmatch
    if not fnmatch.fnmatch(os.path.basename(p), pat) and not (kind == "iq" and p.endswith(".cf32")):
        return None
    return p


def delete_file(kind, name):
    if kind not in ("iq", "pcap", "log"):
        return "cannot delete that kind of file here"
    p = file_path(kind, name)
    if not p:
        return "no such file"
    try:
        if kind == "log":
            open(p, "w").close()
            return "log emptied"
        os.remove(p)
        if p.endswith(".sigmf-data") and os.path.exists(p[:-4] + "meta"):
            os.remove(p[:-4] + "meta")
        return "deleted %s" % os.path.basename(p)
    except OSError as e:
        return "could not delete: %s" % e


def log_lines(sup, job, n=400):
    if not re.match(r"^[a-z0-9_]+$", job or ""):
        return []
    if job.startswith("m_") and pi_on():
        try:
            return _pi("log?job=%s&n=%d" % (job, n), timeout=3).get("lines") or []
        except Exception as e:                           # noqa: BLE001
            return ["(the modem box did not answer: %s)" % e]
    return [_ANSI.sub("", ln.rstrip("\n")) for ln in DB.tail(os.path.join(sup.logdir, "%s.log" % job), n)]


# ------------------------------------------------------------------------------------------------------ wi-fi
def wifi_aps(n=400):
    out = {}
    try:
        with open(fpath("wifi_aps.csv")) as fh:
            for r in csv.DictReader(fh):
                if r.get("bssid"):
                    out[r["bssid"].lower()] = r
    except OSError:
        return []
    rows = list(out.values())[-n:]
    for r in rows:
        r["last"] = (r.get("last_seen_utc") or r.get("time_utc") or "")[11:19]
    return rows


def wifi_state(sup):
    st = {"aps": wifi_aps(), "attempts": {}, "target": sup.wifi_target, "df_mode": sup.df_mode}
    for k, fn in (("wifi", WD._wifi_attempts), ("wifi_watch", WD._wifi_watch_attempts),
                  ("wifi_watch_log", WD._wifi_watch_log)):
        try:
            t = fn(sup)
        except Exception:                                # noqa: BLE001
            t = None
        if t:
            st["attempts"][k] = t
    return st


# ------------------------------------------------------------------------------------------------- page parts
def live(sup):
    """The light poll every page makes (~1.5 s): jobs, system summary, DF, decode and recording headline."""
    snap = MON.snapshot()
    jobs = jobs_with_tree(sup)
    dec = decode_status()
    tgt_df = df_cell_key(sup)
    bearing = None
    try:
        df = WD.df_state(sup)
        bearing = (df or {}).get("bearing")
    except Exception:                                    # noqa: BLE001
        df = None
    if pi_on():
        for k, v in ((REMOTE.get("status") or {}).get("jobs") or {}).items():
            jobs[k] = dict(v, remote=True, running=bool(v.get("running")) and pi_state()["ok"])
    rows = _CELL_CACHE["rows"] if time.time() - _CELL_CACHE["t"] < 10 else cells_rows(sup, light=True)
    counts = {}
    for r in rows:
        counts[r["tech"]] = counts.get(r["tech"], 0) + 1
    alerts = dec.get("alerts") or []
    return {"time": time.strftime("%H:%M:%S"), "jobs": jobs, "host": os.uname().nodename,
            "sys": {"cpu": (snap.get("total") or {}).get("total"), "temp": snap.get("cpu_temp"),
                    "power": snap.get("power_w"), "mem": snap.get("mem"), "ncpu": snap.get("ncpu"),
                    "load": snap.get("load")},
            "df": {"mode": sup.df_mode, "key": tgt_df, "running": sup.running("df"), "bearing": bearing,
                   "target": (df or {}).get("target"), "gain": getattr(sup, "df_gain_note", "")},
            "decode": {"running": sup.running("decode"), "rows": len(dec.get("rows") or []),
                       "alerts": len(alerts), "last_alert": alerts[-1] if alerts else None,
                       "round_s": dec.get("round_s"), "stale": dec.get("stale", False)},
            "cells": counts, "targets": len(read_targets()),
            "targets_hit": len({i for r in rows for i in r.get("target_ids", [])}),
            "rec": {"on": WD.REC["on"], "label": WD.REC["label"], "rows": WD.REC["rows"]},
            "hw": WD.hw_present(), "blades": len(C.list_blades()), "auto": AUTO["log"][-5:],
            "pi": {"enabled": pi_on(), "ok": pi_state()["ok"]} if pi_on() else None}


def part(sup, name, q):
    if name == "cells":
        return {"rows": cells_rows(sup), "targets": read_targets()}
    if name == "modems":
        st = modems_state(sup)
        st["results"] = {k: v for k, v in WD._results(sup, None).items() if k in ("modem", "modem2g", "modem3g", "modem5g")}
        return st
    if name == "decode":
        return decode_state(sup)
    if name == "df":
        d = WD.df_state(sup)
        return {"df": d, "timings": WD._timings(sup), "mode": sup.df_mode, "spacing": sup.spacing,
                "running": sup.running("df"), "gain": getattr(sup, "df_gain_note", ""),
                "blade": blade_for("df"), "wifi_target": sup.wifi_target, "freq_target": sup.freq_target,
                "log": log_lines(sup, "df", 80)}
    if name == "tools":
        tools = [t for t in WD.TOOLS if t["k"] not in ("modem", "modem2g", "modem5g")]
        att = WD._attempts(sup)
        res = WD._results(sup, sup.t0)
        return {"tools": tools, "attempts": att, "results": {k: v for k, v in res.items()
                                                             if k not in ("modem", "modem2g", "modem5g")},
                "timings": WD._timings(sup)}
    if name == "wifi":
        return wifi_state(sup)
    if name == "system":
        return system_state(sup, (q.get("sort") or ["cpu"])[0])
    if name == "files":
        return files_state(sup)
    if name == "settings":
        return {"settings": settings(), "blades": blades(), "calyx": calyx_devices(), "quectel": quectel_devices(),
                "pi": pi_state(),
                "gain": G.summary(), "targets": read_targets(), "spacing": sup.spacing, "auto": AUTO["log"],
                "field": field()}
    if name == "targets":
        return targets_state(sup)
    if name == "array":
        return array_state(sup)
    if name == "log":
        return {"lines": log_lines(sup, (q.get("job") or [""])[0], int((q.get("n") or ["400"])[0]))}
    return {"error": "unknown part %s" % name}


def post(sup, path, b):
    """POST /api/v2/<path> -> dict."""
    if path == "decode":
        return {"msg": decode_action(sup, b)}
    if path == "targets":
        return targets_action(sup, b)
    if path == "spec":
        return spec_action(sup, b)
    if path == "target_now":
        return target_now(sup, b)
    if path in ("modem", "modems") and pi_on():
        try:
            return _pi(path, b, timeout=25)
        except Exception as e:                           # noqa: BLE001
            return {"msg": "the modem box did not answer: %s" % getattr(e, "reason", e)}
    if path == "pi":
        patch = {k: b[k] for k in ("enabled", "host", "port") if k in b}
        if "port" in patch:
            patch["port"] = int(patch["port"] or 8010)
        if "enabled" in patch:
            patch["manual_off"] = not patch["enabled"]      # off on purpose: do not link again by itself
        save_settings({"pi": patch})
        PI_ADDR[0] = None
        REMOTE.update(ok=False, status=None, err="", offsets=None, t_ok=0.0)
        if not pi_on():
            return {"msg": "modems are run by this computer again"}
        try:
            pi_sync_once()
            return {"msg": "connected to the modem box %s" % (REMOTE["status"] or {}).get("host")}
        except Exception as e:                           # noqa: BLE001
            REMOTE.update(ok=False, err=str(getattr(e, "reason", e))[:120])
            return {"msg": "saved, but the modem box does not answer yet: %s" % REMOTE["err"]}
    if path == "settings":
        patch = {k: v for k, v in b.items() if k in ("modems", "blades", "decode", "df", "auto", "region")}
        if pi_on() and ("modems" in patch or "region" in patch):
            try:
                _pi("settings", {k: patch[k] for k in ("modems", "region") if k in patch}, timeout=25)
            except Exception:                            # noqa: BLE001
                pass
            if "modems" in patch:
                save_settings({k: v for k, v in patch.items() if k != "modems"})
                return {"msg": "sent to the modem box"}
        if b.get("spacing"):
            sup.spacing = float(b["spacing"])
        save_settings(patch)
        msg = "settings saved"
        if "region" in patch and "modems" not in patch:        # the Quectel's band list follows the region
            patch_slots = ["quectel"]
        else:
            patch_slots = list(patch.get("modems") or [])
        if patch_slots:                                       # a running modem picks up its new role
            for slot in patch_slots:
                name = "m_" + slot
                if sup.running(name):
                    sup.stop(name)
                    msg += "; " + sup.start(name)
        _CELL_CACHE["t"] = 0
        return {"msg": msg}
    if path == "modem":
        slot = b.get("slot")
        if slot not in SLOTS:
            return {"msg": "unknown modem"}
        if b.get("role") is not None or b.get("usb") is not None or b.get("uk") is not None:
            patch = {}
            for k in ("role", "usb", "uk"):
                if b.get(k) is not None:
                    patch[k] = b[k]
            save_settings({"modems": {slot: patch}})
        name = "m_" + slot
        act = b.get("action")
        if act == "start" or (act is None and b.get("role") and sup.running(name)):
            if sup.running(name):
                sup.stop(name)
            return {"msg": sup.start(name)}
        if act == "stop":
            return {"msg": sup.stop(name)}
        return {"msg": "saved"}
    if path == "modems":                                     # all three at once: start / stop the split
        act = b.get("action")
        msgs = []
        if act == "start" and b.get("default"):
            # "Start all": back to the usual split (Calyx 1 = 2G, Calyx 2 = 4G, Quectel = 5G); a running modem
            # on another role restarts on its default one
            cur = settings()["modems"]
            for slot in SLOTS:
                want = DEFAULTS["modems"][slot]["role"]
                if (cur.get(slot) or {}).get("role") != want:
                    save_settings({"modems": {slot: {"role": want}}})
                    if sup.running("m_" + slot):
                        sup.stop("m_" + slot)
        for slot in SLOTS:
            name = "m_" + slot
            if act == "stop":
                if sup.running(name):
                    msgs.append(sup.stop(name))
            elif act == "start":
                if not sup.running(name):
                    cmd, err = slot_cmd(slot)
                    if err:
                        msgs.append("%s: %s" % (slot, err))
                    else:
                        msgs.append(sup.start(name))
        return {"msg": "; ".join(msgs) or "nothing to do"}
    if path == "array":
        return array_action(sup, b)
    if path == "df_cell":
        r = {"tech": str(b.get("tech") or "").upper(), "chan": int(b.get("chan")), "id": b.get("id"),
             "operator": b.get("operator"), "cell_id": b.get("cell_id")}
        if r["id"] is not None:
            r["id"] = int(r["id"])
        return {"msg": df_cell(sup, r)}
    if path == "system":
        return {"msg": system_action(b)}
    if path == "gain_clear":
        return {"msg": G.clear()}
    if path == "file_delete":
        return {"msg": delete_file(b.get("kind"), b.get("name"))}
    if path == "log_clear":
        return {"msg": sup.clear_log(b.get("job") or None)}
    return {"msg": "unknown request"}

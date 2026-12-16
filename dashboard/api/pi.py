"""The modem box (Pi running pi/agent.py): find it, sync its cell files, its state."""
import json
import os
import time

from dashboard.api.base import _CELL_CACHE, _read_json, _write_json, fpath, settings


# ------------------------------------------------------------------------------- modem box (Pi running pi/agent.py)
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
    pi/agent.py, so another machine with the name is not taken."""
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
            ips = [info[4][0] for info in socket.getaddrinfo(n, port, socket.AF_INET, socket.SOCK_STREAM)]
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
            "pi_uptime": st.get("uptime"), "pi_throttled": st.get("throttled"), "pi_auto": st.get("auto") or [], "addr": REMOTE.get("addr")}

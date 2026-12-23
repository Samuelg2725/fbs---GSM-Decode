"""The background loop: auto-DF on targets, the watchdog that restarts stopped jobs, Pi sync, array."""
import threading
import time

import modems.plan as MP

from dashboard.api.array import array_tick
from dashboard.api.base import AUTO, _auto_note, fpath, save_settings, settings, target_auto
from dashboard.api.cells import cells_rows
from dashboard.api.decode import decode_action
from dashboard.api.lists import _wkey, read_targets, read_watch
from dashboard.api.pi import PI_ADDR, REMOTE, _pi, _pi_find, pi_on, pi_sync_once
from dashboard.api.targets import _spec_expect, df_cell


def auto_tick(sup):
    """Targets with auto-decode (its tick, or "when a target is found: auto decode") go on the decode watch list;
    with auto-DF the first matched target gets DF when DF is idle - it never takes DF away from a cell already being
    DF'd (the pop-up offers the switch) and never takes the blade from the decode service you started."""
    if not settings()["auto"].get("enabled", True):
        return
    ts = [t for t in read_targets() if any(target_auto(t))]
    if not ts:
        return
    rows = cells_rows(sup, light=True)
    watch = {_wkey(e) for e in read_watch()["entries"]}
    for t in sorted(ts, key=lambda t: -(t.get("priority") or 0)):
        hits = [r for r in rows if t["id"] in r.get("target_ids", [])]
        if not hits:
            continue
        adec, adf = target_auto(t)
        if adec and not sup.running("df"):
            for r in hits:
                if r["key"] not in watch:
                    m = decode_action(sup, {"action": "add", "tech": r["tech"], "chan": r["chan"], "id": r["id"],
                                            "label": t.get("label") or "target", "modem_dbm": r.get("rsrp"),
                                            "expect": _spec_expect(t), "source": "target %s" % t["id"]})
                    _auto_note("auto-decode %s (%s): %s" % (r["key"], t.get("label") or t["id"], m))
                    watch.add(r["key"])
        if adf and not sup.running("df") and not sup.running("decode"):
            r = max(hits, key=lambda r: r.get("rsrp") or -999)
            msg = df_cell(sup, r)
            AUTO["df_key"] = r["key"]
            _auto_note("auto-DF %s (%s): %s" % (r["key"], t.get("label") or t["id"], msg))
            break



PLAN = {"plan": None, "pushed": None, "t_push": 0.0, "err": ""}   # the modems' target plan (modems/plan.py)


def modems_in_use(sup):
    """(Calyx slots in use, Quectel in use) from the modem roles - here or on the Pi. Unknown: 1 Calyx + Quectel."""
    try:
        from dashboard.api.modems import modems_state
        slots = [s for s in modems_state(sup).get("slots") or [] if (s.get("role") or "") not in ("", "off")]
    except Exception:                                    # noqa: BLE001
        slots = []
    if not slots:
        return ["calyx1"], True
    cal = [s["slot"] for s in slots if s["slot"].startswith("calyx")]
    return cal, any(s["slot"] == "quectel" for s in slots)


def plan_tick(sup, now=None):
    """Work out what the modems should scan from the targets; write ~/field/modem_plan.json (the scans read it
    every pass) and send it to the Pi when the modems run there. Sent again every minute in case the Pi restarted."""
    now = now or time.time()
    follow = settings()["auto"].get("modems_follow", True)
    ts = [t for t in read_targets() if t.get("tech")]
    cal, q = modems_in_use(sup)
    try:
        fe = max(0, int(settings()["auto"].get("full_every") or 0))   # 0 = only the targets' bands, never a full scan
    except (TypeError, ValueError):
        fe = 0
    plan = MP.build(ts, full_every=fe, calyxes=cal, quectel=q) if follow else {"off": True, "t": now}
    changed = not MP.same(plan, PLAN["plan"])
    if changed:
        PLAN["plan"] = plan
        MP.write(fpath("modem_plan.json"), plan)
        d = MP.describe(plan)
        said = (d["calyx"], d["quectel"]) if follow else None
        if said == PLAN.get("said_txt"):
            pass                                              # same scans as before: nothing new to say
        elif follow and (d["calyx"] or d["quectel"]):
            _auto_note("modems follow the targets - Calyx: %s | Quectel: %s" % (d["calyx"] or "usual scan",
                                                                                 d["quectel"] or "usual scan"))
        elif PLAN.get("said"):
            _auto_note("modems back on their usual scans")
        PLAN["said"] = True
        PLAN["said_txt"] = said
    if pi_on() and (changed or PLAN["pushed"] is not PLAN["plan"] or now - PLAN["t_push"] > 60):
        try:
            r = _pi("plan", PLAN["plan"], timeout=5)
            if "unknown" in str(r.get("msg") or ""):
                PLAN["err"] = "the modem box runs old code - update it (setup/update_pi.sh)"
            else:
                PLAN.update(pushed=PLAN["plan"], err="")
        except Exception as e:                           # noqa: BLE001
            PLAN["err"] = "could not send the plan to the modem box: %s" % getattr(e, "reason", e)
        PLAN["t_push"] = now


def plan_state():
    p = PLAN["plan"] or {}
    d = MP.describe(p) if not p.get("off") else {"calyx": "", "quectel": ""}
    return {"follow": settings()["auto"].get("modems_follow", True), "calyx": d["calyx"], "quectel": d["quectel"],
            "full_every": p.get("full_every"), "t": p.get("t"), "pi": pi_on(),
            "on_pi": pi_on() and PLAN["pushed"] is PLAN["plan"] and not PLAN["err"], "err": PLAN["err"] if pi_on() else ""}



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
                from dashboard.api.heal import heal_tick
                heal_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("self-heal error: %s" % e)
            try:
                from dashboard.api.gps import gps_tick
                gps_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("GPS error: %s" % e)
            try:
                plan_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("modem plan error: %s" % e)
            try:
                cells_rows(sup, light=True)              # keeps the power history going with no page open
            except Exception as e:                       # noqa: BLE001
                _auto_note("cells error: %s" % e)
            try:
                auto_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("auto error: %s" % e)
            try:
                array_tick(sup)
            except Exception as e:                       # noqa: BLE001
                _auto_note("array error: %s" % e)
    threading.Thread(target=loop, daemon=True).start()

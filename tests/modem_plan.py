"""Modems follow the targets, pop-ups when a target is heard, the SDR power baseline. No modem or radio needed.

    python3 tests/modem_plan.py

Checks:
  * modems/plan.py turns targets into the right scans (a 4G target puts both modems on 4G, the Calyx on the
    target's band; 2G 900 / 1800 scanned separately, 3G whole; 5G bands go to the Quectel; every 6th pass is the usual scan),
  * the real calyx_scan.py and quectel_scan.py, run against pretend modems, send those scans,
  * the dashboard writes the plan, keeps Calyx 2 off, raises a "target heard" event once, and shows the SDR's
    level on the modem's scale. Exit code 0 = all passed."""
import json
import os
import sys
import tempfile
import time

if __name__ == "__main__":
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

HOME = tempfile.mkdtemp(prefix="fbs_plan_")
os.environ["HOME"] = HOME                                # ~/field in a scratch folder
os.environ.pop("SUDO_USER", None)
FIELD = os.path.join(HOME, "field")
os.makedirs(FIELD)

import modems.plan as MP                                 # noqa: E402

RESULTS = []


def check(name, ok, note=""):
    RESULTS.append(bool(ok))
    print("  %s %s%s" % ("PASS" if ok else "FAIL", name, "  (%s)" % (note,) if note else ""))


def plan_rules():
    print("plan rules")
    p = MP.build([{"tech": "LTE", "chan": 6300}])
    check("4G target: Calyx scans only band 20", p["calyx"]["jobs"] == [["lte", 20]], p["calyx"])
    check("4G target: Quectel on 4G too", p["quectel"]["rat"] == "lte", p["quectel"])
    p = MP.build([{"tech": "LTE", "chan": 6300}, {"tech": "LTE", "chan": 1617}])
    check("two 4G targets: bands 3 and 20", p["calyx"]["jobs"] == [["lte", 3], ["lte", 20]], p["calyx"])
    p = MP.build([{"tech": "LTE"}])
    check("4G target without a channel: all of 4G", p["calyx"]["jobs"] == [["lte", None]])
    p = MP.build([{"tech": "GSM", "chan": 60}, {"tech": "NR", "chan": 636666}])
    check("2G 900 target: the plain 2G scan", p["calyx"]["jobs"] == [["gsm", None]], p["calyx"])
    check("5G n78 target: Quectel 5G band 78", p["quectel"] == dict(p["quectel"], rat="nr", nr_bands="78"),
          p["quectel"])
    p = MP.build([{"tech": "GSM", "chan": 649}])
    check("2G 1800 target: its own scan (AT^NETSCAN=0,2)", p["calyx"]["jobs"] == [["gsm", 2]], p["calyx"])
    p = MP.build([{"tech": "GSM"}])
    check("2G target, no channel: 900 and 1800", p["calyx"]["jobs"] == [["gsm", None], ["gsm", 2]], p["calyx"])
    p = MP.build([{"tech": "NR", "chan": 636666}, {"tech": "LTE", "chan": 6300}])
    check("4G + 5G targets: Quectel 5G only, the Calyx takes 4G",
          p["quectel"]["rat"] == "nr" and p["calyx"]["jobs"] == [["lte", 20]] and p["lte_on"] == "calyx", p)
    p = MP.build([{"tech": "GSM", "chan": 649}, {"tech": "LTE", "chan": 6300}])
    check("2G + 4G targets: Calyx 2G only, the Quectel takes 4G",
          p["calyx"]["jobs"] == [["gsm", 2]] and p["quectel"]["rat"] == "lte" and p["quectel"]["lte_bands"] == "20", p)
    tg = [{"tech": "GSM", "chan": 649}, {"tech": "LTE", "chan": 6300}, {"tech": "NR", "chan": 152690}]
    p = MP.build(tg)
    check("2G + 4G + 5G, one Calyx: Calyx 2G, Quectel 4G + 5G",
          p["calyx"]["jobs"] == [["gsm", 2]] and p["quectel"]["rat"] == "both", p)
    p = MP.build(tg, calyxes=["calyx1", "calyx2"])
    check("... two Calyx: the spare Calyx takes 4G", p["calyx"]["slots"] == {"calyx1": [["gsm", 2]],
                                                                             "calyx2": [["lte", 20]]}, p["calyx"])
    check("... each Calyx reads its own share", MP.calyx_jobs(p, 1, "calyx2") == [("lte", 20)]
          and MP.calyx_jobs(p, 1, "calyx1") == [("gsm", 2)])
    check("... Targets page says who", MP.covers(tg[1], p) == "Calyx 2: 4G band 20 + Quectel: 4G band 20"
          and MP.covers(tg[0], p) == "Calyx 1: 2G 1800", (MP.covers(tg[1], p), MP.covers(tg[0], p)))
    p = MP.build([{"tech": "GSM"}, {"tech": "UMTS"}], calyxes=["calyx1", "calyx2"])
    check("2G 900 + 1800 + 3G on two Calyx: shared out", sorted(len(v) for v in p["calyx"]["slots"].values()) == [1, 2],
          p["calyx"]["slots"])
    p = MP.build([{"tech": "UMTS", "chan": 10612}])
    check("3G target: Calyx 3G, Quectel left alone", p["calyx"]["jobs"] == [["umts", None]] and p["quectel"] is None)
    p = MP.build([{"operator": "O2"}])
    check("target with no technology: usual scans", p["calyx"] is None and p["quectel"] is None)
    p = MP.build([{"tech": "LTE", "chan": 6300}])
    check("default: only the targets' bands, never a full pass", all(MP.calyx_jobs(p, n) and MP.quectel_pass(p, n)
                                                                   for n in range(1, 20)))
    p = MP.build([{"tech": "LTE", "chan": 6300}], full_every=6)
    check("full_every=6: every 6th pass is the usual scan", MP.calyx_jobs(p, 5) and MP.calyx_jobs(p, 6) is None
          and MP.quectel_pass(p, 6) is None)


def run_calyx(plan, passes):
    import modems.calyx_scan as M
    M.OUT_CSV = os.path.join(FIELD, "modem_cells.csv")
    M.RAW = os.path.join(FIELD, "modem_scan_raw.txt")
    M.SDR_CSV = os.path.join(FIELD, "lte_cells.csv")
    scans = []
    M.find_port = lambda given, imei=None: "/dev/fake"
    M.open_port = lambda port: 99
    M.command = lambda fd, cmd, t=3: "+CFUN: 1\r\nOK" if cmd == "AT+CFUN?" else "OK"
    M.os.close = lambda fd: None

    def scan(fd, rat, band, timeout, quiet=False):
        scans.append((rat, band))
        if len(scans) >= passes * 10:
            raise KeyboardInterrupt
        return ["OK"]
    M.scan = scan
    npass = [0]
    show0 = M.__dict__.setdefault("_show0", M.show)          # the real one (a second run wraps it again)

    def show(*a, **k):
        npass[0] += 1
        if npass[0] >= passes:
            raise KeyboardInterrupt
        return show0(*a, **k)
    M.show = show
    path = os.path.join(FIELD, "plan_c.json")
    MP.write(path, plan)
    sys.argv = ["calyx_scan.py", "--port", "/dev/fake", "--rat", "all", "--loop", "--plan", path, "--no-color"]
    import io
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            M.main()
        except (KeyboardInterrupt, SystemExit):
            pass
    return scans


def calyx():
    print("Calyx scan (pretend modem)")
    p = MP.build([{"tech": "LTE", "chan": 6300}, {"tech": "GSM", "chan": 60}], quectel=False,
                 full_every=6)   # Calyx alone: all
    s = run_calyx(p, 6)
    check("passes 1-5 scan 2G whole and 4G band 20", s[:10] == [(0, None), (2, 20)] * 5, s[:10])
    check("pass 6 is its usual scan (all networks, then 2G 1800)", s[10:12] == [(3, None), (0, 2)], s[10:])
    s = run_calyx({"off": True}, 2)
    check("plan switched off: usual scan", s[:4] == [(3, None), (0, 2)] * 2, s)


def quectel():
    print("Quectel scan (pretend modem)")
    import modems.quectel_scan as Q
    Q.FIELD = FIELD
    Q.OUT_CSV = os.path.join(FIELD, "modem5g_cells.csv")
    Q.RAW = os.path.join(FIELD, "modem5g_raw.txt")
    Q.BANDS_ORIG = os.path.join(FIELD, "quectel_nr5g_band_orig.txt")
    Q.LTE_ORIG = os.path.join(FIELD, "quectel_lte_band_orig.txt")
    Q.modemmanager_running = lambda: False
    Q.find_port = lambda given, *a, **k: "/dev/fake"
    Q.open_port = lambda port: 98
    Q.os.close = lambda fd: None
    state = {"bands": "1:3:7:8:20:28:38:40:78", "lte": "1:3:7:8:20:28:32:38:40", "cmds": [], "sweeps": 0}

    def command(fd, cmd, t=3):
        state["cmds"].append(cmd)
        if cmd == 'AT+QNWPREFCFG="nr5g_band"':
            return '+QNWPREFCFG: "nr5g_band",%s\r\nOK' % state["bands"]
        if cmd.startswith('AT+QNWPREFCFG="nr5g_band",'):
            state["bands"] = cmd.split(",", 1)[1]
            return "OK"
        if cmd == 'AT+QNWPREFCFG="lte_band"':
            return '+QNWPREFCFG: "lte_band",%s\r\nOK' % state["lte"]
        if cmd.startswith('AT+QNWPREFCFG="lte_band",'):
            state["lte"] = cmd.split(",", 1)[1]
            return "OK"
        if cmd.startswith("AT+QSCAN"):
            state["sweeps"] += 1
            if state["sweeps"] > 6:
                raise KeyboardInterrupt
            return '+QSCAN: "NR5G",234,10,636666,1,-90,-11,20,0,1,0\r\nOK'
        return "OK"
    Q.command = command
    sleep0 = time.sleep
    Q.time.sleep = lambda s: None
    path = os.path.join(FIELD, "plan_q.json")
    MP.write(path, MP.build([{"tech": "NR", "chan": 636666}, {"tech": "LTE", "chan": 6300}], calyxes=[],
                            full_every=6))  # no Calyx
    sys.argv = ["quectel_scan.py", "--rat", "nr", "--loop", "--uk", "--plan", path, "--no-color"]
    import io
    import contextlib
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        try:
            Q.main()
        except (KeyboardInterrupt, SystemExit):
            pass
    Q.time.sleep = sleep0
    sw = [c for c in state["cmds"] if c.startswith("AT+QSCAN")]
    check("4G + 5G targets: sweeps 4G and 5G together", sw[:5] == ["AT+QSCAN=3,1"] * 5, sw)
    check("pass 6 is its usual scan (5G)", sw[5:6] == ["AT+QSCAN=2,1"], sw)
    sets = [c.split(",", 1)[1] for c in state["cmds"] if c.startswith('AT+QNWPREFCFG="nr5g_band",')]
    check("5G band list set to the target's band, then back", "78" in sets and sets[-1] == Q.UK_NR_BANDS, sets)
    lte = [c.split(",", 1)[1] for c in state["cmds"] if c.startswith('AT+QNWPREFCFG="lte_band",')]
    check("4G band list set to the target's band, then back", "20" in lte and state["lte"] == "1:3:7:8:20:28:32:38:40",
          lte)


def quectel_keep():
    print("Quectel: only the targets' bands kept")
    import modems.quectel_scan as Q
    cells = [{"rat": "LTE", "band": "20", "arfcn": 6300}, {"rat": "LTE", "band": "1", "arfcn": 347},
             {"rat": "LTE", "band": "", "arfcn": 6400}, {"rat": "NR", "band": "n28", "arfcn": 152690},
             {"rat": "NR", "band": "n78", "arfcn": 651360}]
    k, n = Q.keep_plan_bands(cells, ("lte", None, "20"))
    check("4G band 20 target: only band 20 kept (blank band worked out from the channel)",
          [c["arfcn"] for c in k] == [6300, 6400] and n == 3, k)
    k, n = Q.keep_plan_bands(cells, ("both", "28", "20"))
    check("5G n28 + 4G 20: those two bands kept", [c["arfcn"] for c in k] == [6300, 6400, 152690], k)


def band_picker():
    print("band picker: Calyx 4G bands, dashboard save")
    import argparse
    import modems.calyx_scan as CS
    a = argparse.Namespace(lte_bands=[20, 3], band=None)
    check("Calyx 'all' with 4G bands 20+3: 2G, 3G whole, 4G per band",
          CS.usual_jobs(["all"], a) == [("gsm", None), ("gsm", 2), ("umts", None), ("lte", 20), ("lte", 3)],
          CS.usual_jobs(["all"], a))
    a = argparse.Namespace(lte_bands=None, band=None)
    check("no bands picked: whole scan + 2G 1800", CS.usual_jobs(["all"], a) == [("all", None), ("gsm", 2)],
          CS.usual_jobs(["all"], a))
    check("4G only: no 2G scan added", CS.usual_jobs(["lte"], a) == [("lte", None)], CS.usual_jobs(["lte"], a))
    a = argparse.Namespace(lte_bands=None, band=None, gsm_bands=[1800])
    check("2G 1800 picked: 1800 scan, 3G, 4G - no 900", CS.usual_jobs(["all"], a) == [("gsm", 2), ("umts", None), ("lte", None)],
          CS.usual_jobs(["all"], a))


def dashboard():
    print("dashboard: plan file, Calyx 2 off, target heard pop-up, power baseline")
    import dashboard.state as S
    S.FIELD_DIR = FIELD
    import dashboard.api.base as B
    from dashboard.api.auto import PLAN, plan_tick
    from dashboard.api.modems import slot_cmd
    from dashboard.api.targets import targets_action, targets_state
    from dashboard.api.cells import cells_rows
    import core.common as C

    class Sup(object):
        t0, df_mode, freq_target, wifi_target = 0, "lte", None, None

        def df_target_path(self):
            return os.path.join(FIELD, "none.json")

        def running(self, name):
            return False
    sup = Sup()
    cmd, err = slot_cmd("calyx2")
    check("Calyx 2 is off by default", cmd is None and "not in use" in err, err)
    cmd, err = slot_cmd("quectel")
    check("Quectel defaults to 5G + 4G and reads the plan", cmd and "both" in cmd and "--plan" in cmd, cmd)
    from dashboard.api.routes import post
    post(sup, "modem", {"slot": "quectel", "bands": {"lte": ["20", 3], "nr": [78]}})
    cmd, err = slot_cmd("quectel")
    check("Modems page bands saved: Quectel told 4G 3:20, 5G n78",
          cmd and cmd[cmd.index("--lte-bands") + 1] == "3:20" and "78" in cmd[cmd.index("--bands") + 1], cmd)
    post(sup, "modem", {"slot": "calyx1", "bands": {"lte": [20], "gsm": [1800]}})
    cmd, err = slot_cmd("calyx1")
    check("Calyx 4G band 20 and 2G 1800 picked", cmd and cmd[cmd.index("--lte-bands") + 1] == "20"
          and cmd[cmd.index("--gsm-bands") + 1] == "1800", cmd)
    post(sup, "modem", {"slot": "quectel", "bands": {"lte": [], "nr": []}})
    post(sup, "modem", {"slot": "calyx1", "bands": {"lte": [], "gsm": []}})
    cmd, err = slot_cmd("quectel")
    check("bands cleared: back to every band (UK 5G list)", "--lte-bands" not in cmd and "--uk" in cmd, cmd)
    targets_action(sup, {"action": "add", "target": {"tech": "LTE", "chan": 6300, "cid": 268, "label": "mast A"}})
    plan_tick(sup)
    p = MP.read(os.path.join(FIELD, "modem_plan.json"))
    check("plan file written from the targets", p and p["calyx"]["jobs"] == [["lte", 20]], p)
    t_plan = os.path.getmtime(os.path.join(FIELD, "modem_plan.json"))
    time.sleep(0.05)
    plan_tick(sup)
    check("plan not rewritten when nothing changed", os.path.getmtime(os.path.join(FIELD, "modem_plan.json")) == t_plan)
    B.save_settings({"auto": {"modems_follow": False}})
    plan_tick(sup)
    check("switched off: the scans see no plan", MP.read(os.path.join(FIELD, "modem_plan.json")) is None)
    B.save_settings({"auto": {"modems_follow": True}})
    plan_tick(sup)
    # the modem hears the target; the decode service has it at gain 30, level -25 dBFS
    with open(os.path.join(FIELD, "modem_cells.csv"), "w") as fh:
        fh.write("utc,rat,freq,pci_or_bsic,plmn,tac_or_lac,cell_id,enb,sector,level_dbm,rsrq,barred\n")
        fh.write("%s,LTE,6300,268,23410,100,123456,,,-88,-10,0\n" % C.utc_iso())
    with open(os.path.join(FIELD, "decode_watch.json"), "w") as fh:
        json.dump({"entries": [{"tech": "LTE", "chan": 6300, "id": 268}]}, fh)
    with open(os.path.join(FIELD, "decode_status.json"), "w") as fh:
        json.dump({"t": time.time(), "rows": [{"key": "LTE:6300:268", "tech": "LTE", "chan": 6300, "id": 268,
                                              "status": "decoded", "gain": 30, "level": -25.0,
                                              "last_seen": time.time()}]}, fh)
    with open(os.path.join(FIELD, "gain_pairs.csv"), "w") as fh:      # band 20: level - gain - modem = 35 dB
        fh.write("utc,tech,band,chan,id,modem_dbm,gain,level_dbfs,peak\n")
        for g, lvl, m in ((20, -35, -90), (40, -14, -89), (30, -25, -90)):
            fh.write("x,LTE,LTE B20,6300,268,%d,%d,%d,0.5\n" % (m, g, lvl))
    B._CELL_CACHE["t"] = 0
    rows = cells_rows(sup)
    r = next((x for x in rows if x["key"] == "LTE:6300:268"), {})
    check("target heard: one pop-up event", len(B.HITS) == 1 and B.HITS[0]["label"] == "mast A", B.HITS)
    cells_rows(sup)
    check("no second pop-up while it stays heard", len(B.HITS) == 1)
    check("SDR level on the modem's scale: -25 - 30 - 35 = -90 dBm", r.get("sdr_dbm") == -90.0, r.get("sdr_dbm"))
    check("SDR vs modem difference", r.get("sdr_vs_modem") == -2.0, r.get("sdr_vs_modem"))
    # once the cell's own RSRP is learned (3 pairs: RSRP -55 dBFS at gain 30, modem -88 -> offset 3 dB) it is used
    with open(os.path.join(FIELD, "gain_pairs_rsrp.csv"), "w") as fh:
        fh.write("utc,tech,band,chan,id,modem_dbm,gain,level_dbfs,peak\n")
        for _ in range(3):
            fh.write("x,LTE,LTE B20,6300,268,-88,30,-55,0.5\n")
    st0 = json.load(open(os.path.join(FIELD, "decode_status.json")))
    st0["rows"][0].update(rsrp_dbfs=-58.0, rsrp_gain=20, rsrp_sinr=12.0, rsrp_ok=True, rsrp_t=time.time())
    json.dump(st0, open(os.path.join(FIELD, "decode_status.json"), "w"))
    B._CELL_CACHE["t"] = 0
    r = next((x for x in cells_rows(sup) if x["key"] == "LTE:6300:268"), {})
    check("SDR RSRP preferred, gain taken off: -58 - 20 - 3 = -81 dBm", r.get("sdr_dbm") == -81.0
          and r.get("sdr_kind") == "RSRP", (r.get("sdr_dbm"), r.get("sdr_kind")))
    check("one power number: modem -88 and SDR -81 averaged", r.get("power") in (-85, -84)
          and set(r["power_parts"]) == {"Calyx", "SDR"}, (r.get("power"), r.get("power_parts")))
    st0["rows"][0]["rsrp_ok"] = False
    json.dump(st0, open(os.path.join(FIELD, "decode_status.json"), "w"))
    B._CELL_CACHE["t"] = 0
    r = next((x for x in cells_rows(sup) if x["key"] == "LTE:6300:268"), {})
    check("unreliable RSRP: back to the channel level", r.get("sdr_kind") == "channel level", r.get("sdr_kind"))
    st = targets_state(sup)
    t = st["targets"][0]
    check("Targets page: searched by, SDR dBm, plan", "band 20" in t["search"] and t["sdr_dbm"] == -90.0
          and "band 20" in st["plan"]["calyx"], (t["search"], t["sdr_dbm"], st["plan"]))
    check("plan kept in memory", PLAN["plan"] is not None)


def on_found():
    print("target found: ask / auto decode / auto DF")
    import dashboard.api.auto as AU
    import dashboard.api.base as B
    rows = [{"key": "LTE:6300:1", "tech": "LTE", "chan": 6300, "id": 1, "rsrp": -80, "target_ids": ["a"]},
            {"key": "LTE:1300:2", "tech": "LTE", "chan": 1300, "id": 2, "rsrp": -90, "target_ids": ["b"]}]
    AU.cells_rows = lambda sup, light=False: rows
    AU.read_targets = lambda: [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}]
    AU.read_watch = lambda: {"entries": []}
    done = []
    AU.decode_action = lambda sup, b: done.append(("decode", b["chan"])) or "added"
    AU.df_cell = lambda sup, r: done.append(("df", r["chan"])) or "DF on"
    AU._spec_expect = lambda t: None

    class Sup(object):
        busy = set()

        def running(self, n):
            return n in self.busy
    sup = Sup()
    for mode, busy, want in (("ask", set(), []), ("decode", set(), [("decode", 6300), ("decode", 1300)]),
                             ("df", set(), [("df", 6300)]), ("df", {"df"}, []), ("df", {"decode"}, []),
                             ("decode", {"df"}, [])):
        B.save_settings({"auto": {"on_found": mode, "enabled": True}})
        del done[:]
        sup.busy = busy
        AU.auto_tick(sup)
        check("%s (blade busy with %s): %s" % (mode, ", ".join(busy) or "nothing", want or "nothing done"), done == want,
              done)
    B.save_settings({"auto": {"on_found": "ask"}})


def power_test():
    print("power test: gain stepped round the levelled gain, offset per gain step")
    import dashboard.decode_service as DS
    import core.gain_learn as G
    u = DS.LteUnit.__new__(DS.LteUnit)

    class Svc(object):
        settings = {"power_test": True}

        class lte_args(object):
            hold_gain = False
    u.svc = Svc()
    u.st = {"cycles": 3, "gain_now": 30.0, "gain_now2": 31.0}
    seen = []
    u._visit = lambda full: seen.append((u.st["gain_now"], u.svc.lte_args.hold_gain, full))
    for _ in range(5):
        u.visit(False)
    check("each visit one step: 30, 18, 24, 36, 42 dB, held, full decode",
          seen == [(30.0, True, True), (18.0, True, True), (24.0, True, True), (36.0, True, True), (42.0, True, True)], seen)
    check("levelled gain kept after the test visits", u.st["gain_now"] == 30.0 and not u.svc.lte_args.hold_gain)
    u.svc.settings = {"power_test": False}
    del seen[:]
    u.visit(False)
    check("power test off: normal visit", seen == [(30.0, False, False)], seen)
    m = {"offset": 14.0, "by_gain": {50: {"offset": 12.0, "n": 5}, 20: {"offset": 15.0, "n": 1}}}
    check("offset per gain step used when it has 3+ pairs", G.offset_for(m, 55) == 12.0 and G.offset_for(m, 25) == 14.0
          and G.offset_for(m, None) == 14.0)


def decode_save():
    """Saving decode settings must not hang (it saves while holding the dashboard lock) and must stick."""
    import threading
    import dashboard.state as S
    S.FIELD_DIR = FIELD
    from dashboard.api.decode import decode_action
    from dashboard.api.lists import read_watch
    from dashboard.api.base import settings

    class Sup(object):
        def running(self, n):
            return True

        def start(self, n):
            return ""

        def stop(self, n):
            return ""
    out = []
    t = threading.Thread(target=lambda: out.append(decode_action(Sup(), {
        "action": "settings", "full_every_s": "10", "lost_after": "3", "gsm_full_secs": "2.3", "gain": "30",
        "power_test": True})), daemon=True)
    t.start()
    t.join(10)
    check("decode settings save returns (no lock hang)", bool(out), out)
    check("power test ticked stays ticked", settings()["decode"].get("power_test") is True
          and read_watch()["settings"].get("power_test") is True)
    check("no 'restart the service' note when the gain did not change", out and "restart" not in out[0], out)


def target_flags():
    print("targets: no copies, the cell flag toggles, no pop-up for a cell you just flagged")
    import json
    import dashboard.state as S
    S.FIELD_DIR = FIELD
    import dashboard.api.base as B
    from dashboard.api.targets import targets_action
    from dashboard.api.lists import read_targets
    targets_action(None, {"action": "clear"})
    cell = {"tech": "LTE", "chan": 6300, "cid": 21, "operator": "Vodafone", "label": "Vodafone 4G 6300/21"}
    for _ in range(3):
        targets_action(None, {"action": "add", "target": dict(cell)})
    check("adding the same cell 3 times keeps one target", len(read_targets()) == 1, read_targets())
    r = targets_action(None, {"action": "add", "target": dict(cell)})
    check("says it is already a target", "already" in r["msg"], r["msg"])
    with open(B.fpath("targets.json")) as fh:                  # an older list holding copies
        doc = json.load(fh)
    doc["targets"] = [dict(doc["targets"][0], id="x%d" % i) for i in range(4)]
    with open(B.fpath("targets.json"), "w") as fh:
        json.dump(doc, fh)
    check("copies already in the file show as one", len(read_targets()) == 1, read_targets())
    targets_action(None, {"action": "clear"})
    r = targets_action(None, {"action": "flag", "target": dict(cell)})
    ts = read_targets()
    check("flag on a cell: one target", len(ts) == 1 and r["msg"] == "target added", r["msg"])
    check("just flagged: counted as heard now (no 'target found' pop-up)", B.TSEEN.get(ts[0]["id"], 0) > 0)
    r = targets_action(None, {"action": "flag", "target": dict(cell)})
    check("flag again: target removed", read_targets() == [] and "no longer" in r["msg"], r["msg"])
    targets_action(None, {"action": "add", "target": {"tech": "LTE", "chan": 6300}})
    targets_action(None, {"action": "flag", "target": dict(cell)})
    targets_action(None, {"action": "flag", "target": dict(cell)})
    check("flag off leaves a wider target (whole channel) alone", len(read_targets()) == 1
          and read_targets()[0].get("cid") is None, read_targets())
    targets_action(None, {"action": "clear"})


def band_scans():
    print("band + network entries: the modems scan the band, no pop-ups")
    import dashboard.state as S
    S.FIELD_DIR = FIELD
    import modems.plan as MP
    from dashboard.api.targets import targets_action, _norm_target
    from dashboard.api.lists import read_targets, match_targets, is_scan
    targets_action(None, {"action": "clear"})
    r = targets_action(None, {"action": "replace", "source": "kestrel", "targets": [
        {"tech": "4G", "band": 20}, {"tech": "5G", "band": "n28"}, {"tech": "2G", "band": 1800}, {"tech": "4G", "chan": "b3"}]})
    ts = read_targets()
    check("4 band entries saved", len(ts) == 4 and all(is_scan(t) for t in ts), r["msg"])
    check("labelled 'Scan 4G band 20' / 'Scan 5G band n28'", {"Scan 4G band 20", "Scan 5G band n28", "Scan 2G band 1800",
                                                              "Scan 4G band 3"} == {t["label"] for t in ts},
          [t["label"] for t in ts])
    p = MP.build(ts, calyxes=["calyx1"], quectel=True)
    d = MP.describe(p)
    check("plan: Calyx 2G 1800, Quectel 5G n28 + 4G bands 3 and 20", d["calyx"] == "2G 1800"
          and "n28" in d["quectel"] and "3, 20" in d["quectel"], d)
    cell = {"tech": "LTE", "chan": 6300, "id": 21, "operator": "Vodafone"}
    check("a band entry never matches a cell (no 'target found')", match_targets(cell, ts) == [])
    t, err = _norm_target({"tech": "4G", "band": 20, "operator": "Vodafone"}, "manual")
    check("band + operator is a real target: matches Vodafone on band 20 only",
          match_targets(cell, [t]) == [t] and match_targets(dict(cell, chan=1300), [t]) == [])
    t, err = _norm_target({"band": 20}, "manual")
    check("a band without its network is refused", t is None and "network" in err, err)
    t, err = _norm_target({"tech": "2G", "band": 20}, "manual")
    check("2G band must be 900 or 1800", t is None, err)
    targets_action(None, {"action": "clear"})


def one_power():
    print("one power number per cell: modems + SDR averaged, rising / falling")
    import random
    import dashboard.api.power as PW
    now = time.time()

    def feed(f, srcs, noise=2.0, secs=85, seed=1):
        PW._H.clear()
        rnd = random.Random(seed)
        for name, every, bias in srcs:
            t = now - secs
            while t <= now:
                PW.note("k", name, t, f(t - now) + bias + rnd.gauss(0, noise))
                t += every
        return PW.combined("k", 0.0, now)
    three = (("Calyx", 8, 0), ("Quectel", 20, 4), ("SDR", 12, -3))
    c = feed(lambda x: -75, three)
    check("three sources a few dB apart: one number near the middle", abs(c["dbm"] + 75) <= 2, c)
    wrong = sum(feed(lambda x: -75, three, 2.5, seed=i)["trend"] in ("up", "down") for i in range(300))
    check("standing still: almost never an arrow", wrong <= 9, "%d of 300" % wrong)
    up = sum(feed(lambda x: -75 + x * 10 / 60, three, 2.5, seed=i)["trend"] == "up" for i in range(300))
    dn = sum(feed(lambda x: -75 - x * 10 / 60, three, 2.5, seed=i)["trend"] == "down" for i in range(300))
    check("10 dB a minute stronger / weaker: arrow up / down", up >= 285 and dn >= 285, (up, dn))
    PW._H.clear()
    for i in range(6):
        PW.note("k", "Calyx", now - 60 + i * 10, -75)
    PW.note("k", "Calyx", now, -95)
    c = PW.combined("k", None, now)
    check("one bad reading moves it only a little", c["dbm"] >= -78, c)
    PW._H.clear()
    for i in range(6):
        PW.note("k", "Calyx", now - 50 + i * 10, -75)
        PW.note("k", "SDR", now - 50 + i * 10, -59)
    c = PW.combined("k", 0.0, now)
    check("SDR 16 dB out: left out, and it says so", c["dbm"] == -75 and "+16" in c["left_out"], c)
    c = PW.combined("k", 16.0, now)
    check("SDR offset learned: used again", c["dbm"] == -75 and not c["left_out"], c)
    check("SDR not learned yet: modems only", "SDR" not in PW.combined("k", None, now)["parts"])
    PW.note("k", "Calyx", now, -10)
    check("the same reading twice counts once", len(PW._H["k"]["Calyx"]) == 6)
    PW.prune(now + 200)
    check("old readings forgotten", PW.combined("k", 0.0, now) is None and not PW._H)


def cell_offsets():
    """A cell with 10+ pairs uses its own offset; a new cell of the same band uses the band's."""
    import core.gain_learn as G
    m = {"offset": -8.0, "n": 40, "spread": 3.0, "by_gain": {}, "cells": {"6300:21": {"offset": -4.7, "n": 12},
                                                                            "6225:83": {"offset": -11.3, "n": 4}}}
    check("cell with 10+ pairs: its own offset", G.offset_for(m, 24, "6300", "21") == -4.7)
    check("cell with few pairs: the band's offset", G.offset_for(m, 24, "6225", "83") == -8.0)
    b = G.modem_scale("LTE", 6300, 24, -60, _model={"LTE B20": m}, kind="rsrp", cid=21)
    check("SDR dBm uses the cell's offset and says so", b["dbm"] == -79.3 and b["own"] and b["n"] == 12, b)


def main():
    plan_rules()
    calyx()
    quectel()
    quectel_keep()
    band_picker()
    dashboard()
    on_found()
    power_test()
    decode_save()
    target_flags()
    band_scans()
    one_power()
    cell_offsets()
    ok = all(RESULTS)
    print("%d/%d passed" % (sum(RESULTS), len(RESULTS)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

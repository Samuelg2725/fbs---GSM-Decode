#!/usr/bin/env python3
"""Decode service: ONE blade, MANY cells - 2G, 4G and 5G mixed - decoded and then watched.

The dashboard writes the watch list (~/field/decode_watch.json) when you press Decode on cells in the Cells
table or type a channel in by hand; this service owns the decode blade and works through the list:

  * the radio streams nonstop; hopping between channels of the same kind (4G -> 4G) is a retune of the running
    stream (~3 ms). The list is taken in order 4G, 5G, 2G so the stream only restarts (new sample rate) when the
    kind changes, at most three times a round;
  * the FIRST visit to a channel is a full decode: cell search, then the identity (4G: Cell ID, eNB, sector, TAC,
    operator with srsRAN; 5G: PCI, beams, MIB, SIB1/NCI; 2G: BSIC from the sync burst, then Cell ID, LAC and
    operator from System Information 3 with gr-gsm);
  * after that each visit is a QUICK CHECK that the known cells are still there (4G: each PCI's own sync at its
    known frequency offset; 5G: each PCI's SS/PBCH blocks; 2G: the cell's own SCH bursts, BSIC checked) - about
    0.2-0.5 s;
  * every --full-every seconds per channel (and sooner when a watched cell goes missing) it does the full decode
    again and compares the identity: a cell whose Cell ID / TAC / operator CHANGED, a cell that disappears or comes
    back, raise an alert;
  * 4G works like the LTE scan (lte/decode.py): both antennas, each channel recorded at its cell's own width
    (7.68 / 15.36 / 23.04 / 30.72 Msps once the MIB gives it; channels of the same rate are visited together so
    the stream restarts as little as possible), the gain levelled before every recording that is decoded, and
    an unidentified cell retried every visit (10 tries, then every 3rd visit);
  * the starting gain comes from core/gain_learn.py (this cell's last good gain, else the modems' power through the
    learned per-band offset); every good visit teaches it more.

Output, rewritten after every visit (the dashboard reads them):
  ~/field/decode_status.json   every watched cell: identity, status, seen x of y, decode / check / record /
                               revisit times, gain, level, alerts; and the channels with their timings
  ~/field/decode_log.csv       one row per visit (the dashboard's cycle log)
and one line per visit on the terminal.

    sudo python3 dashboard/decode_service.py                     # follow ~/field/decode_watch.json
    sudo python3 dashboard/decode_service.py --add LTE:6300 NR:628032:32 GSM:13:52    # write these into the list first
Run with LD_LIBRARY_PATH=/usr/local/lib.
"""
import argparse
import json
import math
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 dashboard/decode_service.py): import from the repository folder
    sys.path[0] = HERE
os.environ.setdefault("OPENBLAS_NUM_THREADS", str(max(1, (os.cpu_count() or 4) - 1)))
import numpy as np                                   # noqa: E402

import core.common as C                                   # noqa: E402
import core.gain_learn as G                               # noqa: E402

TECH_ORDER = {"LTE": 0, "NR": 1, "GSM": 2, "UMTS": 3}
GSM_LIF = 0.3e6                  # tune this far above a 2G carrier (keeps the radio's DC spike off the cell)
GSM_QUICK_S = 0.3
MAX_ALERTS = 200


def field():
    return C.field_dir()


def default_watch():
    return os.path.join(field(), "decode_watch.json")


LOG_HEAD = ("utc,kind,unit,visit,how,took_s,record_s,check_s,decode_s,gain,level_dbfs,radio_restarted,heard,result,"
            "air_s,msps,samples,captures,radio_s,proc_s\n")
TALLY = []          # (sample rate, samples, seconds inside the radio call) for every recording of the current visit


def _counted(raw):
    """Wrap a radio's .raw() so every recording a visit makes is counted (how much air, at what rate)."""
    def counted(freq_hz, rate, secs, gain, gain2=None):
        t = time.time()
        out = raw(freq_hz, rate, secs, gain, gain2)
        TALLY.append((float(rate), 0 if out is None else len(out), time.time() - t))
        return out
    return counted


def _air(took):
    """This visit's recordings -> air_s (seconds of signal), msps, samples, captures, radio_s (time spent getting
    the samples), proc_s (the rest of the visit: search + decode)."""
    if not TALLY:
        return {}
    air = sum(n / r for r, n, _ in TALLY if r)
    radio = sum(t for _, _, t in TALLY)
    return {"air_s": air, "msps": round(max(r for r, _, _ in TALLY) / 1e6, 2), "samples": sum(n for _, n, _ in TALLY),
            "captures": len(TALLY), "radio_s": radio, "proc_s": None if took is None else max(0.0, took - radio)}


def entry_key(tech, chan, cid=None):
    return "%s:%s" % (tech, chan) + ("" if cid in (None, "") else ":%s" % cid)


def parse_key(text):
    """'LTE:6300', 'NR:628032:32', 'GSM:13:52' -> dict(tech, chan, id) or None."""
    parts = str(text).strip().upper().split(":")
    if len(parts) < 2 or parts[0] not in TECH_ORDER:
        return None
    try:
        chan = int(parts[1])
        cid = int(parts[2]) if len(parts) > 2 and parts[2] != "" else None
    except ValueError:
        return None
    return {"tech": parts[0], "chan": chan, "id": cid}


def read_watch(path):
    try:
        with open(path) as fh:
            w = json.load(fh)
    except (OSError, ValueError):
        w = {}
    if not isinstance(w, dict):
        w = {}
    w.setdefault("entries", [])
    w.setdefault("settings", {})
    return w


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as fh:
        json.dump(obj, fh, default=str)
    os.replace(tmp, path)


# --------------------------------------------------------------------------------------------- rows
class Row(object):
    """One cell being watched (or found on a watched channel): what it is, how it is doing, the timings."""

    def __init__(self, tech, chan, cid, watched, via):
        self.tech, self.chan, self.id = tech, chan, cid
        self.key = entry_key(tech, chan, cid)
        self.watched = watched           # explicitly in the list (else: found on a watched channel)
        self.via = via
        self.label = ""
        self.ident = None
        self.ident_t = None
        self.prev_ident = None
        self.status = "waiting"
        self.seen = 0
        self.visits = 0
        self.missing = 0
        self.first_seen = None
        self.last_seen = None
        self.decode_s = None             # the last full decode (identity) took
        self.check_s = None              # the last quick "still there" check took
        self.record_s = None
        self.revisit_s = None
        self.gain = None
        self.gain_how = ""
        self.level = None
        self.strength = None
        self.rsrp_dbfs = None            # the cell's own RSRP from the SDR (lte/rsrp.py), with its gain and time
        self.rsrp_gain = None
        self.rsrp_sinr = None
        self.rsrp_ok = None
        self.rsrp_t = None
        self.extra = ""
        self.recheck = ""
        self.modem_dbm = None
        self.expect = None               # {cell_id, tac, operator} the user said this cell should be
        self.mismatch = ""
        self._taught = 0.0

    def to_dict(self):
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}


# --------------------------------------------------------------------------------------------- units
class Unit(object):
    """One channel the blade visits (its cells share the recording)."""

    def __init__(self, svc, tech, chan):
        self.svc, self.tech, self.chan = svc, tech, chan
        self.key = "%s:%s" % (tech, chan)
        self.visits = 0
        self.last_full = 0.0
        self.last_start = None
        self.revisit_s = None
        self.watch_ids = set()           # explicit ids; empty with `all_ids` = every cell on the channel
        self.all_ids = False
        self.last = {}

    def full_due(self, rows):
        s = self.svc.settings
        if self.visits == 0 or getattr(self, "recheck_retry", 0) > 0:   # first visit, or a re-check just missed
            return True
        now = time.time()
        if now - self.last_full >= s["full_every_s"]:
            return True
        missing = any(r.missing >= 2 for r in rows if r.watched)
        return missing and now - self.last_full >= max(3.0, s["full_every_s"] / 3.0)


def _ident_text(tech, ident):
    if not ident:
        return ""
    if tech == "LTE":
        return "Cell ID %s (eNB %s, sector %s) TAC %s %s %s-%s" % (
            ident.get("cell_id"), ident.get("enb"), ident.get("sector"), ident.get("tac"), ident.get("operator") or "?",
            ident.get("mcc"), ident.get("mnc"))
    if tech == "NR":
        return "NCI %s TAC %s %s" % (ident.get("nci", "?"), ident.get("tac", "?"), ident.get("operator") or "?")
    if tech == "UMTS":
        return "Cell ID %s (RNC %s, C-ID %s) LAC %s %s %s-%s" % (
            ident.get("cell_id"), ident.get("rnc"), ident.get("cid"), ident.get("lac"), ident.get("operator") or "?",
            ident.get("mcc"), ident.get("mnc"))
    return "Cell ID %s LAC %s %s %s-%s" % (ident.get("cid"), ident.get("lac"), ident.get("operator") or "?",
                                         ident.get("mcc"), ident.get("mnc"))


def expect_diff(tech, expect, ident):
    """What in a decoded identity differs from what the user said to expect (Cell ID / TAC-LAC / operator)."""
    if not expect or not ident:
        return []
    lac = tech in ("GSM", "UMTS")
    got = {"cell_id": ident.get({"LTE": "cell_id", "NR": "nci", "GSM": "cid", "UMTS": "cell_id"}[tech]),
           "tac": ident.get("lac" if lac else "tac"), "operator": ident.get("operator") or ""}
    out = []
    for k, name in (("cell_id", "Cell ID"), ("tac", "LAC" if lac else "TAC")):
        if expect.get(k) not in (None, "") and got[k] not in (None, "") and str(expect[k]) != str(got[k]):
            out.append("%s %s (expected %s)" % (name, got[k], expect[k]))
    op = str(expect.get("operator") or "").strip().lower()
    if op and got["operator"] and op not in str(got["operator"]).lower():
        out.append("operator %s (expected %s)" % (got["operator"], expect["operator"]))
    return out


def _same_ident(tech, a, b):
    if not a or not b:
        return True
    keys = {"LTE": ("cell_id", "tac", "mcc", "mnc"), "NR": ("nci", "tac"), "GSM": ("cid", "lac", "mcc", "mnc"),
            "UMTS": ("cell_id", "lac", "mcc", "mnc")}[tech]
    return all(str(a.get(k)) == str(b.get(k)) for k in keys)


class LteUnit(Unit):
    """A 4G carrier: lte_track's own cycle (quick check / full search / srsRAN decode / sector checks)."""

    def __init__(self, svc, chan):
        Unit.__init__(self, svc, "LTE", chan)
        import lte.decode as L
        import lte.track as T
        self.L, self.T = L, T
        self.mhz = L.earfcn_to_mhz(chan)
        if self.mhz is None:
            raise ValueError("EARFCN %s is not an LTE downlink channel" % chan)
        a = svc.lte_args
        self.st = T._carrier_state(a, chan, self.mhz)
        self.rate = self.st["rate"]                                   # recording rate: follows the cell's width
        self.ctx = {"writer": svc.iq_writer, "log": T.CycleLog(None), "multi": True, "t_all": svc.t0}

    def seed_gain(self, gain, how):
        self.st["gain_now"] = self.st["gain_now2"] = gain
        self.gain_how = how

    POWER_STEPS = (0, -12, -6, 6, 12)      # power test: dB added to the levelled gain, one step per visit

    def visit(self, full):
        """One visit; with the power test on (Decode page), the gain is stepped round the levelled one instead."""
        if not self.svc.settings.get("power_test") or self.st["cycles"] < 1:
            return self._visit(full)
        a = self.svc.lte_args
        self.pt_n = getattr(self, "pt_n", -1) + 1
        step = self.POWER_STEPS[self.pt_n % len(self.POWER_STEPS)]
        g1, g2 = self.st["gain_now"], self.st["gain_now2"]
        self.st["gain_now"] = max(0.0, min(60.0, g1 + step))
        self.st["gain_now2"] = max(0.0, min(60.0, g2 + step))
        a.hold_gain = True
        try:
            return self._visit(True)
        finally:
            a.hold_gain = False
            self.st["gain_now"], self.st["gain_now2"] = g1, g2

    def _visit(self, full):
        T = self.T
        a = self.svc.lte_args
        cells = self.st["cells"]
        redo = {}
        if full and self.visits:
            self.st["_last_full_search"] = -999                       # a full search for new PCIs this time
            for pci, cell in cells.items():
                if cell.ident and (self.all_ids or pci in self.watch_ids):
                    redo[pci] = cell.ident                            # decode its identity again and compare
                    cell.ident, cell.tries, cell.last_try = None, 0, -999
        elif not full:
            self.st["_last_full_search"] = max(self.st["_last_full_search"], self.st["cycles"])
        t_visit = time.time()
        r = T.visit(a, self.st, self.ctx)
        self.rate = self.st["rate"]                                   # this carrier's recording rate (cell width)
        if r is None or r.get("failed"):
            for pci, old in redo.items():
                cells[pci].ident = old
            return None
        out = {"how": "full decode" if (not r["quick"] or r["full"]) else "quick check", "took": r["took"],
               "record_s": r["t_rec"], "check_s": r["t_search"], "decode_s": r["t_dec"] if r["decodes"] else None,
               "gain": r["gain"], "level": r["level"], "peak": r["peak"], "cells": {},
               "why": ", ".join("PCI %d %s" % (d["pci"], d.get("status") or "failed")
                                for d in r["decodes"] if not d["ok"])}
        decoded_now = {d["pci"] for d in r["decodes"] if d["ok"]}
        for pci, cell in cells.items():
            if pci in redo and not cell.ident:
                cell.ident = redo[pci]                                # not re-decoded this time: keep what we knew
            heard = pci in r["heard"]
            info = r["heard"].get(pci) or {}
            per_dec = [d["secs"] for d in r["decodes"] if d["pci"] == pci]
            rs = cell.rsrp if cell.rsrp and cell.rsrp.get("t", 0) >= t_visit else None   # measured this visit
            out["cells"][pci] = {
                "heard": heard, "strength": info.get("strength"), "rsrp": rs,
                "ident": cell.ident, "status": "decoded" if cell.ident else cell.status,
                "decode_s": per_dec[-1] if per_dec else None,
                "redecoded": pci in decoded_now and pci in redo, "recheck_failed": pci in redo and pci not in decoded_now,
                "prev": redo.get(pci), "label": "%s %s" % (cell.ident.get("operator") or "?", cell.ident.get("cell_id"))
                if cell.ident else "", "extra": cell.how}
        return out


class NrUnit(Unit):
    """A 5G SSB frequency: nr_track's full decode (search + MIB + SIB1) and quick check (each PCI's own blocks)."""

    def __init__(self, svc, chan):
        Unit.__init__(self, svc, "NR", chan)
        import df.blade as D
        import nr.track as NT
        self.NT = NT
        self.car = NT.Carrier(D.nr_arfcn_to_mhz(chan), [])
        if self.car.band is None:
            raise ValueError("NR-ARFCN %s is not in a known 5G band" % chan)

    def seed_gain(self, gain, how):
        import lte.decode as L
        key = "nr_%d" % int(round(self.car.mhz * 1e6 / 1e5))
        if key not in L.carrier_memory():
            L.remember_carrier(key, 0, gain, gain if self.svc.dual else None)
        self.gain_how = how

    def visit(self, full):
        import lte.decode as L
        a = self.svc.nr_args
        car = self.car
        for p in self.watch_ids:
            car.cell(p)
        car.visits += 1
        t0 = time.time()
        out = {"cells": {}, "gain": None, "level": None, "peak": None}
        if full or not car.cells:
            before = {}
            for p, c in car.cells.items():                     # decode the identities again and compare
                before[p], c["ident"] = c.get("ident"), None
            heard = set(self.NT.full_visit(a, car))
            missed = [p for p in car.cells if p not in heard]
            if missed:                                         # sync heard but the MIB failed is still "there"
                q = self.NT.quick_visit(a, car) or {}
                heard |= {p for p in missed if q.get(p)}
            took = time.time() - t0
            out.update(how="full decode", took=took, record_s=None, check_s=None, decode_s=took)
            for p, c in car.cells.items():
                prev = before.get(p)
                fresh = c.get("ident")
                if not fresh and prev:
                    c["ident"] = prev                              # not decoded this time: keep what we knew
                out["cells"][p] = {"heard": p in heard, "strength": None, "ident": c.get("ident"),
                                   "status": c.get("status") or "", "decode_s": took if p in heard else None,
                                   "redecoded": bool(prev and fresh), "recheck_failed": bool(prev and not fresh),
                                   "prev": prev, "label": self.NT.label(c), "extra": "%s beams" % c["beams"] if c.get("beams") else ""}
        else:
            res = self.NT.quick_visit(a, car)
            if res is None:
                return None
            took = time.time() - t0
            out.update(how="quick check", took=took, record_s=car.t_rec, check_s=max(0.0, took - car.t_rec), decode_s=None)
            for p, bs in res.items():
                c = car.cells[p]
                if bs:
                    c["beams"] = len({b.get("beam") for b in bs})
                    c["snr"] = float(np.median([b["snr"] for b in bs]))
                out["cells"][p] = {"heard": bool(bs), "strength": c.get("snr") if bs else None, "ident": c.get("ident"),
                                   "status": c.get("status") or "", "decode_s": None, "redecoded": False,
                                   "recheck_failed": False, "prev": None, "label": self.NT.label(c),
                                   "extra": ("%d beams, SNR %.1f" % (c["beams"], c["snr"])) if bs else ""}
        out["gain"], out["level"], out["peak"] = getattr(a, "gain_now", None), L.LAST_LEVEL[0], L.LAST_PEAK[0]
        return out


class GsmUnit(Unit):
    """A 2G ARFCN: quick check = the cell's own SCH bursts with the BSIC decoded (df/blade.py); full decode = BSIC +
    System Information 3 (Cell ID, LAC, operator) with gr-gsm fed from the same stream."""

    def __init__(self, svc, chan):
        Unit.__init__(self, svc, "GSM", chan)
        import df.blade as D
        self.D = D
        self.mhz = D.gsm_arfcn_to_mhz(chan)
        if not self.mhz:
            raise ValueError("ARFCN %s is not a GSM channel" % chan)
        self.gain = svc.args.gain
        self.gain2 = svc.args.gain
        self.idents = {}                 # bsic -> SI3 identity
        self.gsm_ok = None

    def seed_gain(self, gain, how):
        self.gain = self.gain2 = gain
        self.gain_how = how

    def _record(self, secs):
        import lte.decode as L
        D = self.D
        f = self.mhz * 1e6
        raw = L.RADIO[0].raw(f + GSM_LIF, D.GSM_FS, secs, self.gain, self.gain2)
        if raw is None:
            return None, None, 0.0, -99.0
        n = np.arange(len(raw))
        mix = np.exp(2j * np.pi * GSM_LIF * n / D.GSM_FS)       # the carrier sits at -GSM_LIF: bring it to 0
        x1 = (raw[:, 0].astype(np.float64) + 1j * raw[:, 1]) / 2048.0 * mix
        x2 = ((raw[:, 2].astype(np.float64) + 1j * raw[:, 3]) / 2048.0 * mix) if raw.shape[1] >= 4 else x1
        peak = float(np.max(np.abs(raw))) / 2048.0 if raw.size else 0.0
        level = 10 * math.log10(float(np.mean(np.abs(x1) ** 2)) + 1e-20)
        return x1, x2, peak, level

    def visit(self, full):
        D = self.D
        t0 = time.time()
        secs = self.svc.settings["gsm_full_secs"] if full else GSM_QUICK_S
        x1, x2, peak, level = self._record(secs)
        if x1 is None:
            return None
        t_rec = time.time() - t0
        lam = D.C_LIGHT / (self.mhz * 1e6)
        n = int(D.GSM_FS * GSM_QUICK_S)
        known = sorted(self.watch_ids)
        bsic = known[0] if len(known) == 1 else -1
        t1 = time.time()
        bs, others = D._gsm_bursts(x1[:n], x2[:n], bsic, lam / 2, lam, 0.0)
        heard = set(others)
        if bs:
            heard.add(bsic)
        t_chk = time.time() - t1
        out = {"how": "full decode" if full else "quick check", "record_s": t_rec, "check_s": t_chk, "decode_s": None,
               "gain": self.gain, "level": level, "peak": peak, "cells": {},
               "clone": any(b.get("inst", 1) > 1 for b in bs)}
        decoded = None
        if full:
            t2 = time.time()
            try:
                import gsm.scan as GF
                got = GF.decode_samples(x1, D.GSM_FS, self.mhz * 1e6, self.chan)
                decoded = got.get("cell")
                self.gsm_ok = True
            except ImportError as e:
                self.gsm_ok = False
                C.warn("  2G identity needs gr-gsm (GNU Radio), which could not load: %s" % e)
            except Exception as e:                                # noqa: BLE001
                C.warn("  2G decode failed: %s" % e)
            out["decode_s"] = time.time() - t2
        out["took"] = time.time() - t0
        ids = set(heard) | set(known) | set(self.idents)
        if self.all_ids and not ids and decoded:
            ids = {None}
        main = None
        if heard:
            main = bsic if bsic in heard else max(others, key=others.get) if others else None
        for b in ids:
            prev = self.idents.get(b)
            if decoded and b == main:
                self.idents[b] = decoded
            ident = self.idents.get(b)
            out["cells"][b] = {"heard": b in heard, "strength": others.get(b) if b in others else (len(bs) if b == bsic else None),
                               "ident": ident, "status": "decoded" if ident else ("synced" if b in heard else "not heard"),
                               "decode_s": out["decode_s"] if (decoded and b == main) else None,
                               "redecoded": bool(prev and decoded and b == main),
                               "recheck_failed": bool(full and prev and not (decoded and b == main)), "prev": prev,
                               "label": "%s %s" % (ident.get("operator") or "?", ident.get("cid")) if ident else "",
                               "extra": "%d SCH bursts" % len([x for x in bs if x["kind"] == "SCH"]) if b == bsic and bs else ""}
        # keep the gain right (no auto-gain helper for 2G here)
        if peak >= 0.95 and self.gain > 0:
            self.gain = self.gain2 = max(0.0, self.gain - 6)
        elif 0 < peak < 0.1 and self.gain < 60:
            self.gain = self.gain2 = min(60.0, self.gain + 6)
        return out


class UmtsUnit(Unit):
    """A 3G UARFCN: quick check = which scrambling codes (PSC) are on the carrier now (~80 ms recording); full
    decode = cell search + every cell's BCH over --sib-secs (1.4 s): operator, LAC, RAC, Cell ID (umts_decode)."""

    def __init__(self, svc, chan):
        Unit.__init__(self, svc, "UMTS", chan)
        import umts.decode as UD
        import umts.phy as U
        self.U, self.UD = U, UD
        self.mhz = U.uarfcn_mhz(chan)
        if self.mhz is None:
            raise ValueError("UARFCN %s is not a 3G downlink channel" % chan)
        self.a = UD.make_args(gain=svc.args.gain)
        self.idents = {}                 # psc -> identity
        self.ecio = {}

    def seed_gain(self, gain, how):
        import lte.decode as L
        key = "umts_%d" % int(round(self.mhz * 1e6 / 1e5))
        if key not in L.carrier_memory():
            L.remember_carrier(key, 0, gain)
        self.gain_how = how

    def visit(self, full):
        import lte.decode as L
        U, UD, a = self.U, self.UD, self.a
        t0 = time.time()
        x = UD.record(a, self.mhz * 1e6, U.FS, a.sib_secs if full else a.secs)
        if x is None:
            return None
        t_rec = time.time() - t0
        t1 = time.time()
        y = U.to_baseband(x, U.FS, 0.0)
        found = UD.detect_cells(y[:int(0.07 * U.FS)], a)
        heard = {c["psc"]: c for c in found}
        t_chk = time.time() - t1
        out = {"how": "full decode" if full else "quick check", "record_s": t_rec, "check_s": t_chk,
               "decode_s": None, "gain": getattr(a, "gain_now", None), "level": L.LAST_LEVEL[0],
               "peak": L.LAST_PEAK[0], "cells": {}}
        fresh = {}
        if full and found:
            t2 = time.time()
            todo = [dict(c, uarfcn=self.chan, mhz=self.mhz) for c in found
                    if self.all_ids or c["psc"] in self.watch_ids]
            UD.identify(y, todo, a, found=heard)
            for c in todo:
                x = c.get("ident") or {}
                if x.get("cell_id") is not None or x.get("mcc"):
                    fresh[c["psc"]] = UD.ident_of(x)
            out["decode_s"] = time.time() - t2
        out["took"] = time.time() - t0
        for p in set(heard) | set(self.watch_ids) | set(self.idents):
            prev = self.idents.get(p)
            if p in fresh:
                self.idents[p] = fresh[p] if fresh[p].get("cell_id") is not None or not prev else dict(prev, **{
                    k: v for k, v in fresh[p].items() if v not in (None, "")})
            ident = self.idents.get(p)
            c = heard.get(p)
            out["cells"][p] = {"heard": c is not None, "strength": round(c["ecio"], 1) if c else None,
                               "ident": ident, "status": "decoded" if ident else ("synced" if c else "not heard"),
                               "decode_s": out["decode_s"] if p in fresh else None,
                               "redecoded": bool(prev and p in fresh), "recheck_failed": bool(full and prev and
                                                                                             p not in fresh),
                               "prev": prev, "label": "%s %s" % (ident.get("operator") or "?", ident.get("cell_id"))
                               if ident else "", "extra": ("Ec/Io %.1f dB" % c["ecio"]) if c else ""}
        return out


UNIT_CLASS = {"LTE": LteUnit, "NR": NrUnit, "GSM": GsmUnit, "UMTS": UmtsUnit}


# --------------------------------------------------------------------------------------------- service
class Service(object):
    def __init__(self, args):
        self.args = args
        self.watch_path = os.path.expanduser(args.watch)
        self.status_path = os.path.expanduser(args.status)
        self.log_path = os.path.expanduser(args.log)
        self.dual = not args.rx1_only                          # both antennas unless asked otherwise
        self.t0 = time.time()
        self.units = {}
        self.rows = {}
        self.alerts = []
        self.watch_mtime = None
        self.settings = {"full_every_s": args.full_every, "lost_after": args.lost_after,
                         "gsm_full_secs": args.gsm_full_secs}
        self.entries = []
        self.round_t = None
        self.round_s = None
        self.visit_n = 0
        self.last_modem = 0.0
        self.modem_power = {}
        self.iq_writer = None
        self.lte_args = self._lte_args()
        self.nr_args = self._nr_args()
        self.logf = None
        self.errors = {}
        self.fail_rounds = 0
        self.radio_error = None

    # ---- set-up
    def _lte_args(self):
        import lte.track as T
        extra = ["--earfcn", "6300", "--gain", str(self.args.gain), "--save-iq", "none", "--csv", "", "--log", "",
                 "--max-tries", "10", "--retry-every", "1", "--slow-every", "3"]
        if self.dual:
            extra.append("--dual")
        a = T.build_parser().parse_args(extra)
        a._sector_tried, a._last_full_search = {}, -999
        a.gain_now = a.gain_now2 = a.gain
        a.carriers = []
        a.earfcn_now, a.freq_mhz_now, a._earfcn_now = 6300, 806.0, 6300
        a.full_search_every = 10 ** 9                               # we decide when a full search runs
        a.table_every = 0
        return a

    def _nr_args(self):
        import nr.track as NT
        a = NT.build_parser().parse_args(["--nr-arfcn", "628032", "--gain", str(self.args.gain), "--no-pcap"]
                                         + (["--dual"] if self.dual else []))
        a.secs, a.file, a.gain_now, a.gain_now2 = a.full_secs, None, a.gain, a.gain
        return a

    def open_radio(self):
        import sdr.iq_stream as Q
        import lte.decode as L
        L.RADIO[0] = Q.StreamRadio(self.dual, buffer_s=max(2.6, self.settings["gsm_full_secs"] + 0.4))
        L.RADIO[0].raw = _counted(L.RADIO[0].raw)          # count the air each visit takes (shown per visit)
        L.KEEP_RAW[0] = False
        L.SHOW_LEVELS[0] = False

    def single_antenna(self):
        """Fall back to RX1 (a radio with one receive channel, e.g. a LimeSDR Mini)."""
        self.dual = False
        self.lte_args.dual = False
        self.nr_args.dual = False
        self.close_radio()
        self.open_radio()

    def close_radio(self):
        import lte.decode as L
        if L.RADIO[0] is not None:
            try:
                L.RADIO[0].close()
            except Exception:                                  # noqa: BLE001
                pass
            L.RADIO[0] = None

    # ---- the watch list
    def load_watch(self, force=False):
        try:
            mt = os.path.getmtime(self.watch_path)
        except OSError:
            mt = None
        if not force and mt == self.watch_mtime:
            return False
        self.watch_mtime = mt
        w = read_watch(self.watch_path)
        s = w.get("settings") or {}
        self.settings["power_test"] = bool(s.get("power_test"))
        for k, cast in (("full_every_s", float), ("lost_after", int), ("gsm_full_secs", float)):
            if s.get(k) not in (None, ""):
                try:
                    self.settings[k] = cast(s[k])
                except (TypeError, ValueError):
                    pass
        self.settings["gsm_full_secs"] = max(1.2, min(2.4, self.settings["gsm_full_secs"]))
        self.settings["full_every_s"] = max(2.0, self.settings["full_every_s"])
        entries = []
        for e in w["entries"]:
            if e.get("enabled") is False:
                continue
            k = parse_key(entry_key(e.get("tech", ""), e.get("chan", ""), e.get("id")))
            if k:
                k["label"] = e.get("label") or ""
                k["modem_dbm"] = e.get("modem_dbm")
                k["expect"] = e.get("expect") or None
                entries.append(k)
        self.entries = entries
        want = {}
        for e in entries:
            want.setdefault((e["tech"], e["chan"]), []).append(e)
        for uk in list(self.units):
            if uk not in want:
                del self.units[uk]
        for uk, es in want.items():
            u = self.units.get(uk)
            if u is None:
                try:
                    u = UNIT_CLASS[uk[0]](self, uk[1])
                except Exception as ex:                       # noqa: BLE001
                    self.errors[entry_key(*uk)] = str(ex)
                    C.warn("cannot watch %s: %s" % (entry_key(*uk), ex))
                    continue
                g, how = G.suggest(uk[0], uk[1], es[0]["id"], es[0].get("modem_dbm"))
                if g is not None:
                    u.seed_gain(g, how)
                    C.info("%s: starting gain %g dB (%s)" % (u.key, g, how))
                self.units[uk] = u
            u.watch_ids = {e["id"] for e in es if e["id"] is not None}
            u.all_ids = any(e["id"] is None for e in es)
        keep = set()
        for e in entries:
            k = entry_key(e["tech"], e["chan"], e["id"])
            keep.add(k)
            r = self.rows.get(k)
            if r is None:
                r = self.rows[k] = Row(e["tech"], e["chan"], e["id"], True, k)
            r.watched = True
            r.label = e["label"] or r.label
            if e.get("expect") != r.expect:
                r.expect, r.mismatch = e.get("expect"), ""
                self._check_expect(r)
            if e.get("modem_dbm") not in (None, ""):
                r.modem_dbm = e["modem_dbm"]
        for k in list(self.rows):
            r = self.rows[k]
            if k not in keep and (r.tech, r.chan) not in self.units:
                del self.rows[k]
            elif k not in keep:
                r.watched = False
        C.info("watch list: %d cell(s) on %d channel(s)" % (len(entries), len(self.units)))
        return True

    def order(self):
        """4G, 5G, 2G, 3G; inside 4G the channels recorded at the same rate (cell width) come together, so the
        stream restarts at most once per rate in a round."""
        return sorted(self.units.values(), key=lambda u: (TECH_ORDER[u.tech], getattr(u, "rate", 0), u.chan))

    # ---- modem power for the gain learning
    def refresh_modem(self):
        if time.time() - self.last_modem < 15:
            return
        self.last_modem = time.time()
        try:
            import dashboard.terminal as DB
            f = field()
            mp = {}
            for c in DB.modem_cells(os.path.join(f, "modem_cells.csv"), fresh_s=120):
                mp[entry_key("LTE", c["earfcn"], c["pci"])] = c["level"]
            for c in DB.modem_gsm_cells(os.path.join(f, "modem_cells.csv"), fresh_s=120):
                mp[entry_key("GSM", c["arfcn"], c["bsic"])] = c["level"]
            for c in DB.modem_nr_cells(os.path.join(f, "modem5g_cells.csv"), fresh_s=400):
                mp[entry_key("NR", c["arfcn"], c["pci"])] = c["rsrp"]
            for c in DB.modem_umts_cells(os.path.join(f, "modem_cells.csv"), fresh_s=120):
                mp[entry_key("UMTS", c["arfcn"], c["bsic"])] = c["level"]
            self.modem_power = mp
        except Exception:                                     # noqa: BLE001
            pass

    # ---- alerts
    def alert(self, row, kind, text):
        a = {"t": time.time(), "utc": C.utc_iso(), "key": row.key, "kind": kind, "text": text}
        self.alerts.append(a)
        del self.alerts[:-MAX_ALERTS]
        col = {"changed": "red+bold", "lost": "yellow", "back": "cyan", "new": "green", "clone": "red+bold", "mismatch": "red+bold"}.get(kind, "")
        print("%s  %s" % (C.c(C.now_stamp(), "grey"), C.c("ALERT %s: %s" % (row.key, text), col)), flush=True)
        self._log({"kind": "alert", "unit": row.key, "result": "%s: %s" % (kind, text)})

    # ---- one visit
    def run_visit(self, u):
        rows_u = [r for r in self.rows.values() if (r.tech, r.chan) == (u.tech, u.chan)]
        full = u.full_due(rows_u)
        now = time.time()
        if u.last_start is not None:
            u.revisit_s = now - u.last_start
        u.last_start = now
        import lte.decode as L
        sr = L.RADIO[0]
        st_before = getattr(sr, "st", None)
        C.status("  %s: %s..." % (u.key, "full decode" if full else "quick check"))
        del TALLY[:]
        try:
            res = u.visit(full)
        except Exception as e:                                 # noqa: BLE001
            C.clear_status()
            if self.dual and "one receive channel" in str(e):
                C.warn("  this radio has one receive channel - carrying on with RX1 only")
                self.single_antenna()
                return False
            C.warn("  %s: visit failed: %s" % (u.key, e))
            self.errors[u.key] = str(e)
            res = None
        C.clear_status()
        if res is None:
            self._log({"kind": "visit", "unit": u.key, "how": "full decode" if full else "quick check",
                       "result": "recording failed"})
            time.sleep(0.3)
            return False
        self.errors.pop(u.key, None)
        res.update(_air(res.get("took")))
        switched = getattr(sr, "st", None) is not st_before
        u.visits += 1
        self.visit_n += 1
        if res["how"] == "full decode":
            u.last_full = now
            missed = any(c.get("recheck_failed") for c in res["cells"].values() if c.get("heard"))
            u.recheck_retry = (getattr(u, "recheck_retry", 0) or 3) - 1 if missed else 0
        heard_txt = []
        for cid, c in res["cells"].items():
            k = entry_key(u.tech, u.chan, cid)
            r = self.rows.get(k)
            if r is None:
                if not (u.all_ids or cid in u.watch_ids):
                    continue
                r = self.rows[k] = Row(u.tech, u.chan, cid, False, "%s:%s" % (u.tech, u.chan))
            self._update_row(u, r, res, c)
            if c["heard"]:
                heard_txt.append("%s %s" % ({"GSM": "BSIC", "UMTS": "PSC"}.get(u.tech, "PCI"), cid) +
                                 (" %s" % c["label"] if c["label"] else ""))
        chan_row = self.rows.get(entry_key(u.tech, u.chan))
        if chan_row is not None:                              # a whole-channel entry: a summary of the channel
            n = sum(1 for c in res["cells"].values() if c["heard"])
            chan_row.visits += 1
            chan_row.seen += 1 if n else 0
            chan_row.last_seen = now if n else chan_row.last_seen
            chan_row.status = "channel: %d cell(s) heard" % n if n else "channel: nothing heard"
            chan_row.revisit_s, chan_row.gain, chan_row.gain_how = u.revisit_s, res.get("gain"), getattr(u, "gain_how", "")
            chan_row.level = None if res.get("level") is None else round(res["level"], 1)
            if res["how"] == "quick check":
                chan_row.check_s, chan_row.record_s = res.get("took"), res.get("record_s")
            elif res.get("decode_s") is not None:
                chan_row.decode_s = res["decode_s"]
            chan_row.extra = ", ".join(str(c) for c, v in sorted(res["cells"].items(), key=lambda kv: str(kv[0]))
                                       if v["heard"])
        for r in rows_u:                                      # watched cells the channel did not report at all
            if r.id is not None and r.id not in res["cells"]:
                self._update_row(u, r, res, {"heard": False, "ident": r.ident, "status": r.status, "decode_s": None,
                                             "redecoded": False, "recheck_failed": False, "prev": None,
                                             "label": "", "extra": "", "strength": None})
        u.last = {"how": res["how"], "took": res["took"], "record_s": res.get("record_s"),
                  "air_s": res.get("air_s"), "msps": res.get("msps"), "samples": res.get("samples"),
                  "radio_s": res.get("radio_s"), "proc_s": res.get("proc_s"),
                  "check_s": res.get("check_s"), "decode_s": res.get("decode_s"), "gain": res.get("gain"),
                  "level": res.get("level"), "switched": switched, "t": now}
        print("%s  %s  %s  %s" % (
            C.c(C.now_stamp(), "grey"),
            C.c("%-11s #%-4d %5.2fs  %-11s gain %-4s" % (u.key, u.visits, res["took"], res["how"],
                                                         "%g" % res["gain"] if res.get("gain") is not None else "-"),
                "grey"),
            ("  ".join(heard_txt) if heard_txt else C.c("nothing heard", "red")) +
            (C.c("  not decoded: " + res["why"], "yellow") if res.get("why") else ""),
            C.c("(air %s in %d recording(s) at %s Msps, record %s, check %s, decode %s%s)" % (
                _s(res.get("air_s")), res.get("captures") or 0, "%g" % res["msps"] if res.get("msps") else "-",
                _s(res.get("record_s")), _s(res.get("check_s")), _s(res.get("decode_s")),
                ", radio restarted" if switched else ""), "grey")), flush=True)
        self._log({"kind": "visit", "unit": u.key, "visit": u.visits, "how": res["how"], "took": res["took"],
                   "record_s": res.get("record_s"), "check_s": res.get("check_s"), "decode_s": res.get("decode_s"),
                   "gain": res.get("gain"), "level": res.get("level"), "heard": " ".join(
                       str(c) for c, v in res["cells"].items() if v["heard"]), "switched": switched,
                   "result": ("; ".join(heard_txt) or "nothing heard") +
                   (" | not decoded: " + res["why"] if res.get("why") else ""),
                   **{k: res.get(k) for k in ("air_s", "msps", "samples", "captures", "radio_s", "proc_s")}})
        if res.get("clone") and time.time() - getattr(u, "_clone_said", 0) > 60:
            u._clone_said = time.time()
            for r in rows_u:
                if r.watched:
                    self.alert(r, "clone", "the same BSIC at two different frame timings - two transmitters claiming "
                                           "to be this cell")
                    break
        return True

    def _check_expect(self, r):
        diff = expect_diff(r.tech, r.expect, r.ident)
        text = ", ".join(diff)
        if text and text != r.mismatch:
            self.alert(r, "mismatch", "not the cell you asked for: " + text)
        r.mismatch = text

    def _update_row(self, u, r, res, c):
        now = time.time()
        r.visits += 1
        r.revisit_s = u.revisit_s
        r.gain = res.get("gain")
        r.gain_how = getattr(u, "gain_how", "")
        r.level = None if res.get("level") is None else round(res["level"], 1)
        if res["how"] == "quick check":
            r.check_s = res.get("took")
            r.record_s = res.get("record_s")
        if c.get("decode_s") is not None:
            r.decode_s = c["decode_s"]
        lost_after = self.settings["lost_after"]
        if c["heard"] or (c.get("ident") and c.get("redecoded")):
            if r.status in ("lost",) and r.missing >= lost_after:
                self.alert(r, "back", "heard again after %d visits" % r.missing)
            r.seen += 1
            r.missing = 0
            r.last_seen = now
            r.first_seen = r.first_seen or now
            r.strength = c.get("strength")
            rs = c.get("rsrp")
            if rs and rs.get("gain") is not None:
                r.rsrp_dbfs, r.rsrp_gain, r.rsrp_sinr = rs["rsrp_dbfs"], rs["gain"], rs.get("sinr_db")
                r.rsrp_ok, r.rsrp_t = bool(rs.get("reliable")), rs.get("t")
        else:
            r.missing += 1
            if r.missing == lost_after and r.seen:
                self.alert(r, "lost", "not heard for %d visits" % r.missing)
        new_ident = c.get("ident")
        if new_ident and not r.ident:
            r.ident, r.ident_t = new_ident, now
            self.alert(r, "new", "decoded: %s" % _ident_text(r.tech, new_ident))
        elif new_ident and c.get("redecoded") and not _same_ident(r.tech, r.ident, new_ident):
            r.prev_ident = r.ident
            r.ident, r.ident_t = new_ident, now
            self.alert(r, "changed", "identity CHANGED: was %s, now %s" % (
                _ident_text(r.tech, r.prev_ident), _ident_text(r.tech, new_ident)))
        elif new_ident and c.get("redecoded"):
            r.ident_t = now
        if new_ident:
            self._check_expect(r)
        r.recheck = ("re-checked %s" % time.strftime("%H:%M:%S")) if c.get("redecoded") else (
            "re-check missed" if c.get("recheck_failed") else r.recheck)
        r.extra = c.get("extra") or r.extra
        if r.missing >= lost_after:
            r.status = "lost"
        elif r.missing:
            r.status = "missing"
        elif r.ident:
            r.status = "decoded"
        elif c["heard"]:
            r.status = c.get("status") or "heard"
        # teach the gain memory / modem-power model from good visits
        pk = res.get("peak")
        test = self.settings.get("power_test")          # gains stepped on purpose: not "good gains" to remember
        if c["heard"] and not test and time.time() - r._taught > 30:
            dbm = self.modem_power.get(r.key, r.modem_dbm)
            if dbm is not None:
                r.modem_dbm = dbm
            if G.remember(r.tech, r.chan, r.id, res.get("gain"), res.get("level"), pk):
                r._taught = time.time()
                G.record_pair(r.tech, r.chan, r.id, dbm, res.get("gain"), res.get("level"), pk)
        rs = c.get("rsrp")
        if rs and rs.get("reliable") and time.time() - getattr(r, "_taught_rsrp", 0) > (0 if test else 30):
            dbm = self.modem_power.get(r.key, r.modem_dbm)       # the modem's RSRP of this same cell
            if dbm is not None and G.record_pair(r.tech, r.chan, r.id, dbm, rs["gain"], rs["rsrp_dbfs"], pk,
                                                 kind="rsrp"):
                r._taught_rsrp = time.time()

    # ---- output
    def _log(self, d):
        try:
            if self.logf is None:
                os.makedirs(os.path.dirname(self.log_path) or ".", exist_ok=True)
                new = not os.path.exists(self.log_path)
                self.logf = open(self.log_path, "a", buffering=1)
                if not new:                                    # an older log without the air columns: start afresh
                    with open(self.log_path) as fh:
                        if "air_s" not in fh.readline():
                            self.logf.close()
                            os.replace(self.log_path, self.log_path + ".old")
                            self.logf, new = open(self.log_path, "a", buffering=1), True
                if new:
                    self.logf.write(LOG_HEAD)
            vals = [C.utc_iso(), d.get("kind", ""), d.get("unit", ""), d.get("visit", ""), d.get("how", ""),
                    _r(d.get("took")), _r(d.get("record_s")), _r(d.get("check_s")), _r(d.get("decode_s")),
                    "" if d.get("gain") is None else "%g" % d["gain"],
                    "" if d.get("level") is None else "%.1f" % d["level"], "1" if d.get("switched") else "",
                    d.get("heard", ""), str(d.get("result", "")).replace(",", ";"),
                    _r(d.get("air_s")), "" if not d.get("msps") else "%g" % d["msps"], d.get("samples") or "",
                    d.get("captures") or "", _r(d.get("radio_s")), _r(d.get("proc_s"))]
            self.logf.write(",".join(str(v) for v in vals) + "\n")
        except OSError:
            pass

    def write_status(self, running=True):
        rows = sorted(self.rows.values(), key=lambda r: (TECH_ORDER.get(r.tech, 9), r.chan, -1 if r.id is None else r.id))
        units = []
        for u in self.order():
            units.append({"key": u.key, "tech": u.tech, "chan": u.chan, "visits": u.visits, "revisit_s": u.revisit_s,
                          "last_full": u.last_full, "next_full_s": max(0.0, u.last_full + self.settings["full_every_s"]
                                                                       - time.time()) if u.visits else 0.0,
                          "gain_how": getattr(u, "gain_how", ""), "last": u.last})
        st = {"t": time.time(), "running": running, "pid": os.getpid(), "started": self.t0, "dual": self.dual,
              "settings": self.settings, "round_s": self.round_s, "visits": self.visit_n,
              "rows": [r.to_dict() for r in rows], "units": units, "alerts": self.alerts[-100:],
              "errors": self.errors, "blade": C.blade_serial(), "radio_error": self.radio_error}
        try:
            write_json(self.status_path, st)
        except OSError:
            pass

    # ---- main loop
    def run(self, max_visits=None):
        self.open_radio()
        self.load_watch(force=True)
        self.write_status()
        idle_said = False
        try:
            while max_visits is None or self.visit_n < max_visits:
                self.load_watch()
                self.refresh_modem()
                units = self.order()
                if not units:
                    if not idle_said:
                        C.info("nothing to decode yet - add cells with the Decode button on the dashboard")
                        idle_said = True
                    self.write_status()
                    time.sleep(1.0)
                    continue
                idle_said = False
                t_round = time.time()
                ok_any = False
                for u in units:
                    if self.load_watch():
                        break                                    # the list changed: start the round again
                    ok_any = self.run_visit(u) or ok_any
                    self.write_status()
                    if max_visits is not None and self.visit_n >= max_visits:
                        break
                self.round_s = time.time() - t_round
                if ok_any:
                    self.fail_rounds, self.radio_error = 0, None
                else:
                    # a whole round with no samples: the blade is missing, busy or unplugged - say so, restart the
                    # radio and back off (2, 4 ... 30 s) so a blade plugged in later is picked up
                    self.fail_rounds += 1
                    self.radio_error = "the blade gave no samples (%s)" % (
                        next(iter(self.errors.values()), "no detail") if self.errors else "no detail")
                    wait = min(30, 2 ** min(self.fail_rounds, 5))
                    C.warn("%s - trying again in %d s" % (self.radio_error, wait))
                    self.write_status()
                    self.close_radio()
                    time.sleep(wait)
                    self.open_radio()
        except KeyboardInterrupt:
            C.clear_status()
            print("")
        finally:
            C.ignore_ctrl_c()
            self.write_status(running=False)
            self.close_radio()
            if self.logf:
                self.logf.close()
        self.summary()

    def summary(self):
        t = C.Table(["Cell", "Status", "Identity", "Seen", "Decode s", "Check s", "Revisit s", "Gain"])
        for r in sorted(self.rows.values(), key=lambda r: (TECH_ORDER.get(r.tech, 9), r.chan, r.id or -1)):
            t.add([r.key, r.status, _ident_text(r.tech, r.ident) or "-", "%d/%d" % (r.seen, r.visits),
                   _s(r.decode_s), _s(r.check_s), _s(r.revisit_s), "-" if r.gain is None else "%g" % r.gain])
        t.show("Decode service summary   (%.0f s, %d visits)" % (time.time() - self.t0, self.visit_n))


def _s(v):
    return "-" if v is None else "%.2fs" % v


def _r(v):
    return "" if v is None else "%.3f" % v


def add_entries(path, keys):
    w = read_watch(path)
    have = {entry_key(e.get("tech"), e.get("chan"), e.get("id")) for e in w["entries"]}
    for k in keys:
        e = parse_key(k)
        if not e:
            sys.exit("not a cell: %r (use LTE:6300, LTE:6300:21, NR:628032:32, GSM:13:52)" % k)
        if entry_key(e["tech"], e["chan"], e["id"]) not in have:
            e["added"] = time.time()
            w["entries"].append(e)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    write_json(path, w)


def build_parser():
    ap = argparse.ArgumentParser(description="Decode many 2G/4G/5G cells with one blade, then watch them.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--watch", default=None, help="watch list file (default ~/field/decode_watch.json)")
    ap.add_argument("--status", default=None, help="status file (default ~/field/decode_status.json)")
    ap.add_argument("--log", default=None, help="per-visit log (default ~/field/decode_log.csv)")
    ap.add_argument("--add", nargs="+", metavar="CELL", help="add cells to the watch list first, e.g. LTE:6300:21")
    ap.add_argument("--rx1-only", action="store_true",
                    help="use RX1 only (default: both antennas, as the LTE scan; falls back to RX1 by itself on a "
                         "radio with one receive channel)")
    ap.add_argument("--dual", action="store_true", help=argparse.SUPPRESS)   # the default now; kept for old commands
    ap.add_argument("--gain", type=float, default=30.0, help="gain when nothing better is known (default 30)")
    ap.add_argument("--full-every", type=float, default=10.0,
                    help="full decode of each channel every N seconds (default 10; quick checks in between)")
    ap.add_argument("--lost-after", type=int, default=3, help="alert when a cell is missed N visits in a row")
    ap.add_argument("--gsm-full-secs", type=float, default=2.3, help="air recorded for a 2G identity decode, s")
    ap.add_argument("--visits", type=int, default=None, help="stop after this many visits (testing)")
    pcap_args = ap.add_argument_group("pcap")
    pcap_args.add_argument("--no-pcap", action="store_true", help="do not save decoded messages to a pcap")
    ap.add_argument("--no-color", action="store_true", help="plain text output")
    return ap


def main():
    args = build_parser().parse_args()
    f = field()
    args.watch = args.watch or os.path.join(f, "decode_watch.json")
    args.status = args.status or os.path.join(f, "decode_status.json")
    args.log = args.log or os.path.join(f, "decode_log.csv")
    if args.no_color:
        C.set_colour(False)
    if args.add:
        add_entries(os.path.expanduser(args.watch), args.add)
    import lte.decode as L
    import lte.fastsync as lte_fastsync
    lte_fastsync.install()
    L.clean_leftovers()
    C.be_nice()
    if not args.no_pcap:
        try:
            import core.pcap as pcap_out
            L.PCAP[0] = pcap_out.PcapWriter(os.path.join(f, "pcap", "decode_%s.pcapng" % time.strftime("%Y%m%d_%H%M%S")))
        except Exception:                                      # noqa: BLE001
            L.PCAP[0] = None
    C.heading("Decode service   watch list %s%s" % (args.watch, "   blade %s" % C.blade_serial() if C.blade_serial() else ""))
    C.info("full decode of each channel every %g s, quick checks in between; %s" % (
        args.full_every, "RX1 only" if args.rx1_only else "both antennas"))
    C.stop_on_first_ctrl_c()
    svc = Service(args)
    svc.run(max_visits=args.visits)
    if L.PCAP[0] is not None:
        try:
            import core.pcap as pcap_out
            pcap_out.report(L.PCAP[0])
        except Exception:                                      # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

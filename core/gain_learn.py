#!/usr/bin/env python3
"""Starting gain for the BladeRF from what the modems already measured - so a decode or DF on a cell the modem
has reported starts at (nearly) the right gain instead of hunting for it over the first few recordings.

Two things are kept in ~/field:

  gain_book.json   the last GOOD gain per cell and per carrier (the blade's level was in range, nothing
                   clipped). The quickest answer: the same cell from the same spot wants the same gain.
  gain_pairs.csv   one row each time the blade settles on a good gain for a cell the modem also reports:
                   utc, tech, band, chan, id, modem_dbm, gain, level_dbfs, peak
                   From these, per band, the blade's level at 0 dB gain sits a steady amount above or below the
                   modem's power ("offset"). The modem's antenna is not the blade's and other carriers in the
                   blade's bandwidth add power, so the offset is learned per band from real pairs (median, so a
                   few odd readings do not matter), not assumed.

gain_pairs_rsrp.csv  the same with the cell's OWN RSRP measured by the blade (lte/rsrp.py) instead of the whole
                   channel's level - like for like with the modem's RSRP, so the offset is only antennas,
                   cables and the radio's calibration, and other cells on the channel do not move it.

modem_scale() is the same model turned round: the blade's level and gain -> the modem's dBm scale (the power
baseline shown next to the modem's power on the Cells and Targets pages).

suggest() answers in this order: this cell's last good gain -> this carrier's -> the band model with the
modem's current power (needs >= MIN_PAIRS pairs in that band) -> None (the caller's own default/auto gain).
The automatic gain in the tools still fine-tunes from there.
"""
import csv
import json
import os
import statistics
import sys
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
if __name__ == "__main__":       # run as a file (python3 core/gain_learn.py): import from the repository folder
    sys.path[0] = HERE
import core.common as C                                   # noqa: E402

TARGET_LEVEL = -22.0          # dBFS mean level the decoders like (OFDM peaks ~11 dB above: about half full scale)
MIN_PAIRS = 3
CELL_MIN_PAIRS = 10            # a cell uses its own offset once it has this many pairs
BOOK_MAX_AGE_S = 7 * 86400
GAIN_MIN, GAIN_MAX = 0.0, 60.0
_LOCK = threading.Lock()


def field():
    return C.field_dir()


def book_path():
    return os.path.join(field(), "gain_book.json")


def pairs_path(kind="level"):
    """level: the blade's whole-channel level; rsrp: the cell's own RSRP from the blade (lte/rsrp.py)."""
    return os.path.join(field(), "gain_pairs.csv" if kind == "level" else "gain_pairs_%s.csv" % kind)


def band_of(tech, chan):
    """'LTE B20', 'NR n78', 'GSM 900' ... - the learning is per band."""
    tech = (tech or "").upper()
    try:
        chan = int(chan)
    except (TypeError, ValueError):
        return "%s ?" % tech
    if tech == "LTE":
        try:
            from core.cell_freq import lte_carrier
            return "LTE B%s" % lte_carrier(chan).band
        except Exception:                             # noqa: BLE001
            for lo, hi, b in ((0, 599, 1), (1200, 1949, 3), (2750, 3449, 7), (3450, 3799, 8), (6150, 6449, 20),
                              (9210, 9659, 28), (37750, 38249, 38), (38650, 39649, 40)):
                if lo <= chan <= hi:
                    return "LTE B%d" % b
            return "LTE ?"
    if tech == "UMTS":
        from core.cell_freq import umts_band_of_uarfcn
        return "UMTS B%s" % (umts_band_of_uarfcn(chan) or "?")
    if tech == "NR":
        from core.cell_freq import nr_arfcn_to_mhz, nr_band_of_mhz
        return "NR %s" % (nr_band_of_mhz(nr_arfcn_to_mhz(chan)) or "?")
    if tech == "GSM":
        return "GSM 1800" if 512 <= chan <= 885 else "GSM 900"
    return "%s ?" % tech


def _load_book():
    try:
        with open(book_path()) as fh:
            b = json.load(fh)
            return b if isinstance(b, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_book(b):
    p = book_path()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(b, fh, indent=1, sort_keys=True)
        os.replace(tmp, p)
    except OSError:
        pass


def cell_key(tech, chan, cid=None):
    return "%s:%s" % ((tech or "").upper(), chan) + ("" if cid in (None, "") else ":%s" % cid)


def good(peak, level):
    """A reading worth learning from: nothing clipped and the signal well clear of the floor."""
    return peak is not None and 0.08 <= peak < 0.95 and level is not None and level > -60


def remember(tech, chan, cid, gain, level, peak, gain2=None):
    """Store this cell's (and its carrier's) good gain."""
    if gain is None or not good(peak, level):
        return False
    with _LOCK:
        b = _load_book()
        rec = {"gain": float(gain), "level": round(float(level), 1), "t": int(time.time())}
        if gain2 is not None:
            rec["gain2"] = float(gain2)
        b[cell_key(tech, chan, cid)] = rec
        b[cell_key(tech, chan)] = rec
        _save_book(b)
    return True


def record_pair(tech, chan, cid, modem_dbm, gain, level, peak, kind="level"):
    """One (modem power, blade gain, blade level) pair for the band model. kind="rsrp": level is the cell's own
    RSRP in dBFS per resource element (lower than a whole-channel level, so the -60 floor does not apply)."""
    if modem_dbm in (None, "") or gain is None or level is None:
        return False
    if kind == "level" and not good(peak, level):
        return False
    if kind != "level" and not (peak is None or 0.02 <= peak < 0.95):
        return False
    try:
        modem_dbm = float(modem_dbm)
    except (TypeError, ValueError):
        return False
    p = pairs_path(kind)
    with _LOCK:
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            new = not os.path.exists(p)
            with open(p, "a") as fh:
                if new:
                    fh.write("utc,tech,band,chan,id,modem_dbm,gain,level_dbfs,peak\n")
                fh.write("%s,%s,%s,%s,%s,%.1f,%.1f,%.1f,%.3f\n" % (
                    C.utc_iso(), (tech or "").upper(), band_of(tech, chan), chan, "" if cid is None else cid,
                    modem_dbm, float(gain), float(level), float(peak)))
        except OSError:
            return False
    return True


def model(max_rows=4000, kind="level"):
    """Per band: {"offset": median(level - gain - modem_dbm), "n": pairs, "spread": IQR/2, "last": utc}."""
    rows = {}
    p = pairs_path(kind)
    try:
        with open(p) as fh:
            all_rows = list(csv.DictReader(fh))[-max_rows:]
    except OSError:
        return {}
    for r in all_rows:
        try:
            off = float(r["level_dbfs"]) - float(r["gain"]) - float(r["modem_dbm"])
        except (KeyError, TypeError, ValueError):
            continue
        try:
            g = float(r["gain"])
        except (KeyError, TypeError, ValueError):
            g = 0.0
        rows.setdefault(r.get("band") or "?", []).append((off, g, r.get("utc", ""), "%s:%s" % (r.get("chan"), r.get("id"))))
    out = {}
    for band, v in rows.items():
        offs = sorted(x[0] for x in v[-200:])
        q = statistics.quantiles(offs, n=4) if len(offs) >= 4 else [offs[0], offs[len(offs) // 2], offs[-1]]
        by = {}
        cells = {}
        for o, g, _t, ck in v[-400:]:
            by.setdefault(gain_step(g), []).append(o)
        for o, _g, _t, ck in v:
            cells.setdefault(ck, []).append(o)
        out[band] = {"offset": round(statistics.median(offs), 1), "n": len(v), "spread": round((q[-1] - q[0]) / 2, 1),
                     "last": v[-1][2],
                     "by_gain": {k: {"offset": round(statistics.median(x), 1), "n": len(x)} for k, x in sorted(by.items())},
                     "cells": {k: {"offset": round(statistics.median(x[-200:]), 1), "n": len(x)} for k, x in cells.items()}}
    return out


def gain_step(gain):
    """The 10 dB gain step a gain falls in (0, 10, 20 ...) - the offset is kept per step too."""
    return int(max(0.0, float(gain)) // 10 * 10)


def offset_for(m, gain=None, chan=None, cid=None):
    """The offset to use: this cell's own when it has CELL_MIN_PAIRS pairs (two antennas can see each mast a few dB
    differently, so cells of one band differ), else the band's at this gain step when that step has MIN_PAIRS pairs
    (the blade's gain steps are not exactly 1 dB everywhere), else the band's median."""
    if chan is not None and cid not in (None, ""):
        c = (m.get("cells") or {}).get("%s:%s" % (chan, cid))
        if c and c["n"] >= CELL_MIN_PAIRS:
            return c["offset"]
    if gain is not None:
        s = (m.get("by_gain") or {}).get(gain_step(gain))
        if s and s["n"] >= MIN_PAIRS:
            return s["offset"]
    return m["offset"]


def suggest(tech, chan, cid=None, modem_dbm=None, target_level=TARGET_LEVEL, _model=None):
    """-> (gain, how) or (None, None). how: 'this cell', 'this carrier', 'modem power (band ...)'."""
    b = _load_book()
    now = time.time()
    for k, how in ((cell_key(tech, chan, cid), "this cell's last good gain"),
                   (cell_key(tech, chan), "this carrier's last good gain")):
        if cid is None and k != cell_key(tech, chan):
            continue
        r = b.get(k)
        if r and now - r.get("t", 0) < BOOK_MAX_AGE_S:
            return float(r["gain"]), how
    if modem_dbm not in (None, ""):
        try:
            modem_dbm = float(modem_dbm)
        except (TypeError, ValueError):
            modem_dbm = None
    if modem_dbm is not None:
        m = (_model if _model is not None else model()).get(band_of(tech, chan))
        if m and m["n"] >= MIN_PAIRS:
            g = target_level - (modem_dbm + m["offset"])
            g = target_level - (modem_dbm + offset_for(m, g))         # the offset at about that gain
            g = max(GAIN_MIN, min(GAIN_MAX, round(g)))
            return float(g), "modem power %.0f dBm (%s, %d pairs)" % (modem_dbm, band_of(tech, chan), m["n"])
    return None, None


def modem_scale(tech, chan, gain, level, _model=None, kind="level", cid=None):
    """The power baseline: the blade's level put on the modem's dBm scale, so SDR and modem readings can be compared
    however the blade's gain moves. level - gain removes the gain (the blade's gain is in dB), and the band's
    learned offset (blade level - gain - modem power, from real pairs) lines it up with the modem.
    -> {"rel": level - gain (dBFS at 0 dB gain), "dbm": modem-scale dBm or None until the band has MIN_PAIRS pairs,
        "spread": the band's spread dB, "n": pairs}  or None when there is no reading."""
    try:
        rel = float(level) - float(gain)
    except (TypeError, ValueError):
        return None
    m = (_model if _model is not None else model(kind=kind)).get(band_of(tech, chan))
    if not m or m["n"] < MIN_PAIRS:
        return {"rel": round(rel, 1), "dbm": None, "spread": None, "n": (m or {}).get("n", 0)}
    c = (m.get("cells") or {}).get("%s:%s" % (chan, cid)) if cid not in (None, "") else None
    own = bool(c and c["n"] >= CELL_MIN_PAIRS)
    return {"rel": round(rel, 1), "dbm": round(rel - offset_for(m, gain, chan, cid), 1), "spread": m["spread"],
            "n": c["n"] if own else m["n"], "own": own}


def summary():
    """For the dashboard's Settings page: the band model and how many cells are remembered."""
    b = _load_book()
    return {"bands": model(), "bands_rsrp": model(kind="rsrp"), "cells": sum(1 for k in b if k.count(":") >= 2), "carriers": sum(1 for k in b if k.count(":") == 1),
            "target_level": TARGET_LEVEL, "min_pairs": MIN_PAIRS}


def clear():
    for p in (book_path(), pairs_path(), pairs_path("rsrp")):
        try:
            os.remove(p)
        except OSError:
            pass
    return "gain memory and modem-power pairs cleared"


if __name__ == "__main__":
    print(json.dumps(summary(), indent=1))

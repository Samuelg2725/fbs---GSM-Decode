#!/usr/bin/env python3
"""The handover between the decoding radio and the direction-finding radios.

In the full rig the decoding BladeRF identifies a cell and then tells the DF BladeRFs which one to point at. A
cell's EARFCN and PCI alone are NOT unique - a fake base station deliberately clones them - so the handover
carries the cell's whole fingerprint: its identity (Cell ID, operator), its frequency error (CFO), its
bandwidth and its antenna ports. The DF side gates on all of it, so it isolates one physical cell even when
another is on the same EARFCN and PCI, and anything that shares the PCI but not the rest stands out as a
possible clone.

For now the handover is a small JSON file: lte/decode.py and the modem scans write it (--df-target), df/blade.py
reads it (--target). It lives in core/ because both sides use it and neither should depend on the other. Later the same fields can go over a socket between the boxes without changing either side.

    {"targets": [ {earfcn, freq_mhz, band, pci, cfo_hz, bandwidth_rb, ports,
                   cell_id, enb, sector, tac, mcc, mnc, operator, mib_hex, sib1_hex,
                   status, utc, source, radio}, ... ]}

The DF side needs a shared clock across the radios for CFO and timing to carry across boxes (the same clock
that makes the two DF blades one coherent array); on one blade, decode-then-DF, they carry for free.
"""
import json
import os
import time

FIELDS = ("earfcn", "freq_mhz", "band", "pci", "cfo_hz", "timing_ms", "bandwidth_rb", "ports",
          "cell_id", "enb", "sector", "tac", "mcc", "mnc", "operator", "mib_hex", "sib1_hex",
          "status", "utc", "source", "radio")

# resource blocks a decoded MIB width (srsRAN's n_prb) means, for the fingerprint's bandwidth_rb
_PRB = {6: 6, 15: 15, 25: 25, 50: 50, 75: 75, 100: 100}


def fingerprint(cell, source="lte_decode", radio="BladeRF"):
    """Turn one of lte/decode.py's decoded-cell dicts into a flat fingerprint. Unknown fields come back None."""
    ident = cell.get("ident") or {}
    fp = {
        "earfcn": cell.get("earfcn"),
        "freq_mhz": cell.get("mhz"),
        "band": cell.get("band"),
        "pci": cell.get("pci"),
        "cfo_hz": _num(cell.get("offset")),
        "timing_ms": _num(cell.get("timing_ms")),
        "bandwidth_rb": _PRB.get(cell.get("mib")),
        "ports": cell.get("ports"),
        "cell_id": ident.get("cell_id"),
        "enb": ident.get("enb"),
        "sector": ident.get("sector"),
        "tac": ident.get("tac"),
        "mcc": ident.get("mcc"),
        "mnc": ident.get("mnc"),
        "operator": ident.get("operator") or None,
        "mib_hex": cell.get("mib_hex"),
        "sib1_hex": cell.get("sib1_hex"),
        "status": cell.get("status"),
        "utc": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
        "source": source,
        "radio": radio,
    }
    return {k: fp.get(k) for k in FIELDS}


def _num(v):
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def label(fp):
    """A short human label for a fingerprint: who the cell is, for the DF display and CSV."""
    pci = fp.get("pci")
    cid = fp.get("cell_id")
    op = fp.get("operator")
    bits = []
    if cid is not None:
        bits.append("Cell ID %s" % cid)
    if op:
        bits.append(op)
    who = " ".join(bits) or ("PCI %s" % pci)
    return "EARFCN %s PCI %s (%s)" % (fp.get("earfcn"), pci, who)


def write_targets(path, cells, source="lte_decode", radio="BladeRF"):
    """Write fingerprints for the given decoded cells to path (as {"targets": [...]}). Cells already written for
    the same (earfcn, pci) are replaced, so a looping decode keeps one current fingerprint per cell. Returns the
    number of targets now in the file."""
    path = os.path.expanduser(path)
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    have = []
    if os.path.exists(path):
        try:
            have = read_all(path)
        except (OSError, ValueError):
            have = []
    new = [fingerprint(c, source, radio) for c in cells]
    keys = {(f["earfcn"], f["pci"]) for f in new}
    merged = [f for f in have if (f.get("earfcn"), f.get("pci")) not in keys] + new
    with open(path, "w") as fh:
        json.dump({"targets": merged}, fh, indent=1, default=str)
    return len(merged)


def read_all(path):
    """Every fingerprint in a target file, as a list."""
    with open(os.path.expanduser(path)) as fh:
        data = json.load(fh)
    if isinstance(data, dict) and "targets" in data:
        return list(data["targets"])
    if isinstance(data, dict):
        return [data]
    return list(data)


def read_target(path, pci=None, earfcn=None):
    """Pick one fingerprint from a target file. With pci (and/or earfcn) given, the one that matches; otherwise
    the single target if there is only one. Returns (fingerprint, [[every target]]) - the second item lets the
    caller list the choices when it cannot pick. fingerprint is None when it cannot pick one."""
    allf = read_all(path)
    cand = allf
    if earfcn is not None:
        cand = [f for f in cand if f.get("earfcn") == earfcn]
    if pci is not None:
        cand = [f for f in cand if f.get("pci") == pci]
    if len(cand) == 1:
        return cand[0], allf
    if pci is None and earfcn is None and len(allf) == 1:
        return allf[0], allf
    return None, allf


def _selftest():
    import tempfile
    cell = {"pci": 21, "mhz": 806.0, "earfcn": 6300, "band": "20", "offset": -412.5, "timing_ms": 6.679,
            "mib": 50, "ports": 2, "mib_hex": "abcd01", "sib1_hex": "00ff",
            "ident": {"cell_id": 12345, "enb": 48, "sector": 9, "tac": 4321, "mcc": 234, "mnc": "20",
                      "operator": "Three"}, "status": "decoded"}
    decoy = {"pci": 21, "mhz": 806.0, "earfcn": 6300, "band": "20", "offset": 50.0, "mib": 25, "ports": 1,
             "ident": {}, "status": "MIB only"}
    ok = True
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "t.json")
        n = write_targets(p, [cell])
        ok = ok and n == 1
        fp, allf = read_target(p)
        ok = ok and fp["cfo_hz"] == -412.5 and fp["bandwidth_rb"] == 50 and fp["cell_id"] == 12345 \
            and fp["timing_ms"] == 6.679
        print("  round-trip: %s  |  %s" % ("ok" if fp["pci"] == 21 else "FAILED", label(fp)))
        # a second cell on a different EARFCN, then re-writing the first replaces, not duplicates
        n = write_targets(p, [dict(cell, earfcn=1617, mhz=1815.1)])
        ok = ok and n == 2
        n = write_targets(p, [dict(cell, offset=-400.0)])
        ok = ok and n == 2                                   # replaced, not a third
        fp2, _ = read_target(p, pci=21, earfcn=6300)
        ok = ok and fp2 and fp2["cfo_hz"] == -400.0
        print("  replace-in-place: %s (2 targets, cfo updated to %s)" % ("ok" if ok else "FAILED",
                                                                         fp2 and fp2["cfo_hz"]))
        # ambiguous: two PCIs the same on one EARFCN cannot be auto-picked without more
        write_targets(p, [decoy], source="lte_decode")       # same earfcn+pci -> still replaces to 1 on that key
        amb, allf = read_target(os.path.join(d, "t.json"))
        print("  targets in file: %d" % len(allf))
    print("core/df_target.py self-test %s" % ("passed" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    import sys
    sys.exit(_selftest())

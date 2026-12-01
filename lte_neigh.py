#!/usr/bin/env python3
"""LTE neighbour lists from a cell's system information (SIB4 / SIB5 / SIB6 / SIB7 / SIB24), as printed by the
patched srsRAN pdsch_ue ("SI-JSON ..." lines, with SRSRAN_ALL_SI=1). Used by lte_decode.py --neighbours.

What a cell tells phones about the cells around it:
  SIB4   other cells on the SAME EARFCN (PCIs), and PCIs phones must not use (black list)
  SIB5   other LTE EARFCNs to measure, sometimes with their PCIs
  SIB6   3G (UMTS) channels
  SIB7   2G (GSM) channels (ARFCNs)
  SIB24  5G (NR) channels
"""
import json
import re

SI_JSON_RE = re.compile(r"SI-JSON (.+)$", re.M)


def empty():
    return {"intra": set(), "intra_black": set(), "inter": {}, "utra": set(), "geran": set(), "nr": set(),
            "sibs": set()}


def _walk(node, key=None):
    """(key, value) for every field anywhere in the JSON."""
    if isinstance(node, dict):
        for k, v in node.items():
            yield k, v
            yield from _walk(v, k)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, key)


def _geran(cf):
    """GERAN carrier frequencies (36.331 CarrierFreqsGERAN) -> ARFCNs."""
    start = cf.get("startingARFCN")
    if start is None:
        return []
    out = [start]
    f = cf.get("followingARFCNs") or {}
    if "explicitListOfARFCNs" in f:
        out += list(f["explicitListOfARFCNs"])
    elif "equallySpacedARFCNs" in f:
        e = f["equallySpacedARFCNs"]
        sp, n = e.get("arfcn-Spacing", 1), e.get("numberOfFollowingARFCNs", 0)
        out += [(start + sp * (i + 1)) % 1024 for i in range(n)]
    elif "variableBitMapOfARFCNs" in f:
        bits = f["variableBitMapOfARFCNs"]
        if isinstance(bits, str) and all(c in "0123456789abcdefABCDEF" for c in bits):
            bits = "".join("{:04b}".format(int(c, 16)) for c in bits)
        out += [(start + i + 1) % 1024 for i, b in enumerate(str(bits)) if b == "1"]
    return out


def add(neigh, si):
    """Add one decoded SystemInformation message (parsed JSON) to neigh."""
    for k, v in _walk(si):
        if not isinstance(k, str):
            continue
        if re.fullmatch(r"sib\d+(-v\d+)?", k):
            neigh["sibs"].add(k.split("-")[0].upper())
        if k == "intraFreqNeighCellList" and isinstance(v, list):
            neigh["intra"].update(c["physCellId"] for c in v if isinstance(c, dict) and "physCellId" in c)
        elif k == "intraFreqBlackCellList" and isinstance(v, list):
            for c in v:
                start = c.get("start") if isinstance(c, dict) else None
                if start is not None:
                    neigh["intra_black"].add(start)
        elif k == "interFreqCarrierFreqList" and isinstance(v, list):
            for c in v:
                if not isinstance(c, dict) or "dl-CarrierFreq" not in c:
                    continue
                pcis = neigh["inter"].setdefault(c["dl-CarrierFreq"], set())
                pcis.update(x["physCellId"] for x in c.get("interFreqNeighCellList", []) if "physCellId" in x)
        elif k in ("carrierFreqListUTRA-FDD", "carrierFreqListUTRA-TDD") and isinstance(v, list):
            neigh["utra"].update(c["carrierFreq"] for c in v if isinstance(c, dict) and "carrierFreq" in c)
        elif k == "carrierFreqsInfoList" and isinstance(v, list):
            for c in v:
                if isinstance(c, dict) and "carrierFreqs" in c:
                    neigh["geran"].update(_geran(c["carrierFreqs"]))
        elif k.startswith("carrierFreqListNR") and isinstance(v, list):
            for c in v:
                if isinstance(c, dict):
                    f = next((c[x] for x in c if x.startswith("carrierFreq")), None)
                    if isinstance(f, int):
                        neigh["nr"].add(f)


def from_text(text, neigh=None):
    """All SI-JSON lines in pdsch_ue's output -> neighbour dict (None if there were none)."""
    found = False
    neigh = neigh or empty()
    for m in SI_JSON_RE.finditer(text):
        try:
            add(neigh, json.loads(m.group(1)))
            found = True
        except ValueError:
            continue
    return neigh if found else None


def ranges(nums):
    nums = sorted(set(nums))
    out, i = [], 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        out.append(str(nums[i]) if i == j else "%d-%d" % (nums[i], nums[j]))
        i = j + 1
    return " ".join(out)


def text(neigh, own_earfcn=None):
    """One readable line."""
    return " | ".join(parts(neigh)) or "none listed"


def parts(neigh):
    """The neighbour list as short pieces (one per kind, long LTE lists split), for tables."""
    parts = []
    if neigh["intra"]:
        parts.append("same EARFCN: PCI %s" % ", ".join(map(str, sorted(neigh["intra"]))))
    if neigh["inter"]:
        bare = [str(e) for e, p in sorted(neigh["inter"].items()) if not p]
        if bare:
            parts.append("LTE EARFCN " + ", ".join(bare))
        for e, p in sorted(neigh["inter"].items()):
            if p:
                parts.append("LTE EARFCN %d: PCI %s" % (e, ", ".join(map(str, sorted(p)))))
    if neigh["utra"]:
        parts.append("3G UARFCN %s" % ", ".join(map(str, sorted(neigh["utra"]))))
    if neigh["geran"]:
        parts.append("GSM ARFCN %s" % ranges(neigh["geran"]))
    if neigh["nr"]:
        parts.append("5G NR-ARFCN %s" % ", ".join(map(str, sorted(neigh["nr"]))))
    if neigh["intra_black"]:
        parts.append("black-listed PCI %s" % ", ".join(map(str, sorted(neigh["intra_black"]))))
    return parts

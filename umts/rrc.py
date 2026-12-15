#!/usr/bin/env python3
"""3G RRC on the BCH: BCCH-BCH messages -> system information blocks -> operator, LAC, RAC and Cell ID.

Uses pycrate's 3G RRC ASN.1 (installed, or the copy in third_party/pycrate - the rig is offline in the field).
Also builds the BCH blocks of a synthetic cell for the self-test.
"""
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # the repository folder
_RRC = {}


def rrc():
    """pycrate's RRC3G module (about 2 s to load the first time)."""
    if "m" not in _RRC:
        try:
            from pycrate_asn1dir import RRC3G                    # noqa: F401
        except ImportError:
            sys.path.insert(0, os.path.join(HERE, "third_party", "pycrate"))
            from pycrate_asn1dir import RRC3G                    # noqa: F811
        _RRC["m"] = RRC3G
    return _RRC["m"]


def available():
    try:
        rrc()
        return True
    except Exception:                                            # noqa: BLE001
        return False


def bits_to_bytes(bits):
    bits = list(bits) + [0] * (-len(bits) % 8)
    return bytes(int("".join(str(int(b)) for b in bits[i:i + 8]), 2) for i in range(0, len(bits), 8))


def _bs_bits(v):
    """pycrate BIT STRING value (int, length) -> list of bits."""
    val, n = v
    return [(val >> (n - 1 - k)) & 1 for k in range(n)]


def _bits_bs(bits):
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return (v, len(bits))


# SIB type enumeration names used here
SIB_NAMES = {"masterInformationBlock": "MIB", "systemInformationBlockType1": "SIB1",
             "systemInformationBlockType3": "SIB3", "systemInformationBlockType5": "SIB5",
             "systemInformationBlockType11": "SIB11", "systemInformationBlockType7": "SIB7",
             "schedulingBlock1": "SB1", "schedulingBlock2": "SB2"}


class SibCollector(object):
    """Re-assembles system information blocks from BCCH-BCH messages (segments by SIB type)."""

    def __init__(self):
        self.parts = {}                  # sib type -> {"count": n, "seg": {index: bits}}
        self.complete = {}               # sib type -> bits
        self.messages = 0
        self.sfn = None

    def _seg(self, t, idx, bits, count=None):
        p = self.parts.setdefault(t, {"count": None, "seg": {}})
        if idx == 0:
            p["seg"] = {}
            p["count"] = count
        p["seg"][idx] = bits
        if p["count"] and all(i in p["seg"] for i in range(p["count"])):
            self.complete[t] = sum((p["seg"][i] for i in range(p["count"])), [])
            self.parts.pop(t, None)

    def add_block(self, tb_bits):
        """One decoded 246-bit transport block. -> the SFN of its first frame, or None if it does not parse."""
        R = rrc()
        msg = R.Class_definitions.BCCH_BCH_Message
        try:
            msg.from_uper(bits_to_bytes(tb_bits))
        except Exception:                                        # noqa: BLE001
            return None
        v = msg.get_val()["message"]
        self.messages += 1
        sfn = 2 * v["sfn-Prime"]
        self.sfn = sfn
        kind, pl = v["payload"]

        def complete_list(lst):
            for it in lst:
                self.complete[it["sib-Type"]] = _bs_bits(it["sib-Data-variable"])

        def first(x):
            self._seg(x["sib-Type"], 0, _bs_bits(x.get("sib-Data-fixed") or x.get("sib-Data-variable")),
                      x["seg-Count"])

        def last(x):
            self._seg(x["sib-Type"], x["segmentIndex"], _bs_bits(x.get("sib-Data-variable")
                                                                 or x.get("sib-Data-fixed")))
        if kind == "firstSegment":
            first(pl)
        elif kind == "subsequentSegment":
            self._seg(pl["sib-Type"], pl["segmentIndex"], _bs_bits(pl["sib-Data-fixed"]))
        elif kind in ("lastSegmentShort", "lastSegment"):
            last(pl)
        elif kind == "lastAndFirst":
            last(pl["lastSegmentShort"])
            first(pl["firstSegment"])
        elif kind == "lastAndComplete":
            last(pl["lastSegmentShort"])
            complete_list(pl["completeSIB-List"])
        elif kind == "lastAndCompleteAndFirst":
            last(pl["lastSegmentShort"])
            complete_list(pl["completeSIB-List"])
            first(pl["firstSegment"])
        elif kind == "completeSIB-List":
            complete_list(pl)
        elif kind == "completeAndFirst":
            complete_list(pl["completeSIB-List"])
            first(pl["firstSegment"])
        elif kind == "completeSIB":
            self.complete[pl["sib-Type"]] = _bs_bits(pl["sib-Data-fixed"])
        return sfn

    def decoded(self):
        """-> dict with whatever was decoded: mcc, mnc, lac, rac, cell_id (28 bits), rnc, cid, sibs (names)."""
        R = rrc()
        I = R.InformationElements
        out = {"sibs": sorted(SIB_NAMES.get(t, t) for t in self.complete)}
        b = self.complete.get("masterInformationBlock")
        if b:
            try:
                I.MasterInformationBlock.from_uper(bits_to_bytes(b))
                v = I.MasterInformationBlock.get_val()
                kind, p = v["plmn-Type"]
                if kind in ("gsm-MAP", "gsm-MAP-and-ANSI-41"):
                    pid = p["plmn-Identity"]
                    out["mcc"] = "".join(str(d) for d in pid["mcc"])
                    out["mnc"] = "".join(str(d) for d in pid["mnc"])
                out["mib_tag"] = v["mib-ValueTag"]
                out["scheduled"] = [s["sibSb-Type"][0] for s in v["sibSb-ReferenceList"]]
            except Exception as e:                               # noqa: BLE001
                out["mib_error"] = str(e)[:80]
        b = self.complete.get("systemInformationBlockType1")
        if b:
            try:
                I.SysInfoType1.from_uper(bits_to_bytes(b))
                v = I.SysInfoType1.get_val()
                nas = v["cn-CommonGSM-MAP-NAS-SysInfo"]
                if len(nas) >= 2:
                    out["lac"] = nas[0] << 8 | nas[1]
                for d in v["cn-DomainSysInfoList"]:
                    if d["cn-DomainIdentity"] == "ps-domain" and d["cn-Type"][0] == "gsm-MAP" and d["cn-Type"][1]:
                        out["rac"] = d["cn-Type"][1][0]
            except Exception as e:                               # noqa: BLE001
                out["sib1_error"] = str(e)[:80]
        b = self.complete.get("systemInformationBlockType3")
        if b:
            try:
                I.SysInfoType3.from_uper(bits_to_bytes(b))
                v = I.SysInfoType3.get_val()
                cid = v["cellIdentity"][0]
                out["cell_id"] = cid
                out["rnc"] = cid >> 16
                out["cid"] = cid & 0xffff
                cb = v["cellAccessRestriction"]["cellBarred"][0]
                out["barred"] = cb == "barred"
            except Exception as e:                               # noqa: BLE001
                out["sib3_error"] = str(e)[:80]
        return out


# ------------------------------------------------------------------------------------------ synthetic BCH
def encode_sibs(mcc="234", mnc="15", lac=0x1a2b, rac=7, cell_id=0x0abc123):
    """UPER bits of a MIB, SIB1 and SIB3 for a test cell -> {sib type: bits}."""
    R = rrc()
    I = R.InformationElements
    out = {}
    mib = {"mib-ValueTag": 3,
           "plmn-Type": ("gsm-MAP", {"plmn-Identity": {"mcc": [int(d) for d in mcc], "mnc": [int(d) for d in mnc]}}),
           "sibSb-ReferenceList": [
               {"sibSb-Type": ("sysInfoType1", 1), "scheduling": {"scheduling": {"sib-Pos": ("rep32", 1)}}},
               {"sibSb-Type": ("sysInfoType3", 1), "scheduling": {"scheduling": {"segCount": 2,
                                                                                 "sib-Pos": ("rep32", 3)}}}]}
    I.MasterInformationBlock.set_val(mib)
    out["masterInformationBlock"] = _bits_of(I.MasterInformationBlock)
    sib1 = {"cn-CommonGSM-MAP-NAS-SysInfo": bytes([lac >> 8, lac & 0xff]),
            "cn-DomainSysInfoList": [
                {"cn-DomainIdentity": "cs-domain", "cn-Type": ("gsm-MAP", b"\x1e\x01"), "cn-DRX-CycleLengthCoeff": 7},
                {"cn-DomainIdentity": "ps-domain", "cn-Type": ("gsm-MAP", bytes([rac, 0x80])),
                 "cn-DRX-CycleLengthCoeff": 7}],
            "ue-IdleTimersAndConstants": {"t-300": "ms1000", "n-300": 3, "t-312": 1, "n-312": "s1"}}
    I.SysInfoType1.set_val(sib1)
    out["systemInformationBlockType1"] = _bits_of(I.SysInfoType1)
    sib3 = {"sib4indicator": False, "cellIdentity": (cell_id, 28),
            "cellSelectReselectInfo": {
                "cellSelectQualityMeasure": ("cpich-Ec-N0", {}),
                "modeSpecificInfo": ("fdd", {"q-QualMin": -18, "q-RxlevMin": -58}),
                "q-Hyst-l-S": 2, "t-Reselection-S": 1, "maxAllowedUL-TX-Power": 24},
            "cellAccessRestriction": {"cellBarred": ("notBarred", 0), "cellReservedForOperatorUse": "notReserved",
                                      "cellReservationExtension": "notReserved"}}
    I.SysInfoType3.set_val(sib3)
    # padded with zeros (ignored by the decoder) so the self-test also sends a segmented SIB
    out["systemInformationBlockType3"] = (_bits_of(I.SysInfoType3) + [0] * 520)[:520]
    return out


def _bits_of(obj):
    """UPER encoding of a pycrate object as bits (padded to whole bytes - trailing zeros do not change a SIB)."""
    return [(byte >> (7 - k)) & 1 for byte in obj.to_uper() for k in range(8)]


def bch_blocks(sibs, schedule):
    """BCH transport blocks (246 bits) of a test cell. schedule: list of (sfn % period == pos, period, sib type) - a
    SIB longer than one block is sent in consecutive TTIs. -> function sfn (even) -> 246 bits."""
    R = rrc()
    msg = R.Class_definitions.BCCH_BCH_Message

    def segments(t):
        b = sibs[t]
        if len(b) <= 214:
            return [("completeSIB-List", [{"sib-Type": t, "sib-Data-variable": _bits_bs(b)}])]
        segs, rest = [], b
        first = rest[:222] + [0] * max(0, 222 - len(rest))
        rest = rest[222:]
        chunks = []
        while len(rest) > 214:
            chunks.append(rest[:222])
            rest = rest[222:]
        if not rest:
            rest = [0]
        n = 1 + len(chunks) + 1
        segs.append(("firstSegment", {"sib-Type": t, "seg-Count": n, "sib-Data-fixed": _bits_bs(first)}))
        for i, c in enumerate(chunks):
            segs.append(("subsequentSegment", {"sib-Type": t, "segmentIndex": i + 1, "sib-Data-fixed": _bits_bs(c)}))
        segs.append(("lastSegmentShort", {"sib-Type": t, "segmentIndex": n - 1, "sib-Data-variable": _bits_bs(rest)}))
        return segs

    plan = {}
    for pos, period, t in schedule:
        for i, s in enumerate(segments(t)):
            plan.setdefault((pos + 2 * i) % period, []).append((period, s))

    def tb(sfn):
        payload = ("noSegment", 0)
        for key, items in plan.items():
            for period, s in items:
                if sfn % period == key:
                    payload = s
        msg.set_val({"message": {"sfn-Prime": (sfn // 2) % 2048, "payload": payload}})
        bits = [(byte >> (7 - k)) & 1 for byte in msg.to_uper() for k in range(8)]
        return (bits + [0] * 246)[:246]
    return tb

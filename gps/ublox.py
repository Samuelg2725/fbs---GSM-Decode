"""u-blox ZED-F9R messages: read NMEA and UBX from the USB serial stream, and build the few UBX commands we send.

Only what the rig needs:
  UBX NAV-PVT     position, speed, course over ground (headMot) and the fused vehicle heading (headVeh)
  UBX NAV-ATT     vehicle roll / pitch / heading with accuracy (dead-reckoning fusion)
  UBX ESF-STATUS  is the sensor fusion running (0 init, 1 fusion, 2 suspended, 3 disabled)
  UBX ACK / NAK   answers to our configuration
  NMEA GGA / RMC  fallback when the UBX messages are not switched on (position, fix, course)

Nothing here touches a port: Parser.feed(bytes) -> list of decoded messages (dicts with "type")."""
import calendar
import struct

SYNC = b"\xb5\x62"

# UBX class / id
NAV_PVT = (0x01, 0x07)
NAV_ATT = (0x01, 0x05)
ESF_STATUS = (0x10, 0x10)
ACK_ACK = (0x05, 0x01)
ACK_NAK = (0x05, 0x00)
CFG_VALSET = (0x06, 0x8A)

FIX_NAMES = {0: "no fix", 1: "dead reckoning only", 2: "2D", 3: "3D", 4: "GNSS + dead reckoning", 5: "time only"}
FUSION_NAMES = {0: "initialising (drive a little)", 1: "fusion on", 2: "fusion suspended", 3: "fusion off"}

# Configuration keys (u-blox F9 interface description). Each is sent in its own CFG-VALSET so one key an older
# firmware does not know cannot stop the others being set.
CONFIG = [
    ("USB output UBX", 0x10780001, 1, 1),                # CFG-USBOUTPROT-UBX (L)
    ("NAV-PVT on USB every fix", 0x20910009, 1, 1),      # CFG-MSGOUT-UBX_NAV_PVT_USB (U1)
    ("NAV-ATT on USB every fix", 0x20910022, 1, 1),      # CFG-MSGOUT-UBX_NAV_ATT_USB (U1)
    ("ESF-STATUS on USB every fix", 0x20910108, 1, 1),   # CFG-MSGOUT-UBX_ESF_STATUS_USB (U1)
    ("IMU mount auto-alignment", 0x10060027, 1, 1),      # CFG-SFIMU-AUTO_MNTALG_ENA (L)
]


def checksum(body):
    a = b = 0
    for x in body:
        a = (a + x) & 0xFF
        b = (b + a) & 0xFF
    return bytes((a, b))


def ubx(cls, mid, payload=b""):
    body = bytes((cls, mid)) + struct.pack("<H", len(payload)) + payload
    return SYNC + body + checksum(body)


def valset(key, value, size, layers=0x03):
    """CFG-VALSET of one key into RAM + battery-backed RAM (layers 1|2): kept until the battery runs down, not
    written to flash."""
    fmt = {1: "<B", 2: "<H", 4: "<I"}[size]
    return ubx(*CFG_VALSET, payload=struct.pack("<BBH", 0, layers, 0) + struct.pack("<I", key) + struct.pack(fmt, value))


def nmea_checksum_ok(line):
    if not line.startswith("$") or "*" not in line:
        return False
    body, _, cs = line[1:].partition("*")
    x = 0
    for ch in body:
        x ^= ord(ch)
    try:
        return int(cs[:2], 16) == x
    except ValueError:
        return False


def _nmea_deg(v, hemi):
    if not v:
        return None
    d = int(float(v) / 100)
    m = float(v) - d * 100
    out = d + m / 60.0
    return -out if hemi in ("S", "W") else out


def parse_nmea(line):
    """GGA / RMC sentence (any talker: GP, GN, GA...) -> dict or None."""
    line = line.strip()
    if not nmea_checksum_ok(line):
        return None
    f = line[1:].split("*")[0].split(",")
    kind = f[0][2:]
    try:
        if kind == "GGA" and len(f) >= 10:
            q = int(f[6] or 0)
            return {"type": "GGA", "time": f[1], "lat": _nmea_deg(f[2], f[3]), "lon": _nmea_deg(f[4], f[5]),
                    "quality": q, "sats": int(f[7] or 0), "hdop": float(f[8]) if f[8] else None,
                    "alt_m": float(f[9]) if f[9] else None}
        if kind == "RMC" and len(f) >= 10:
            return {"type": "RMC", "time": f[1], "ok": f[2] == "A", "lat": _nmea_deg(f[3], f[4]),
                    "lon": _nmea_deg(f[5], f[6]), "speed_mps": float(f[7]) * 0.514444 if f[7] else None,
                    "course": float(f[8]) if f[8] else None, "date": f[9]}
    except (ValueError, IndexError):
        return None
    return None


def parse_ubx(cls, mid, p):
    """Decode one UBX payload we care about -> dict or None."""
    if (cls, mid) == NAV_PVT and len(p) >= 92:
        (itow, year, month, day, hour, minute, sec, valid, tacc, nano, fix, flags, flags2, nsv, lon, lat, height,
         hmsl, hacc, vacc, veln, vele, veld, gspeed, headmot, sacc, headacc, pdop) = struct.unpack_from(
            "<IHBBBBBBIiBBBBiiiiIIiiiiiIIH", p, 0)
        headveh = struct.unpack_from("<i", p, 84)[0]
        return {"type": "PVT", "itow": itow,
                "utc": "%04d-%02d-%02dT%02d:%02d:%02d" % (year, month, day, hour, minute, sec)
                if valid & 0x03 == 0x03 else None,
                "epoch": calendar.timegm((year, month, day, hour, minute, sec, 0, 0, 0)) + nano * 1e-9
                if valid & 0x03 == 0x03 else None,
                "fix": fix, "fix_ok": bool(flags & 0x01), "rtk": (flags >> 6) & 0x03, "sats": nsv,
                "lat": lat * 1e-7, "lon": lon * 1e-7, "alt_m": hmsl / 1000.0, "h_acc_m": hacc / 1000.0,
                "speed_mps": gspeed / 1000.0, "head_mot": headmot * 1e-5, "head_acc": headacc * 1e-5,
                "head_veh": headveh * 1e-5, "head_veh_ok": bool(flags & 0x20), "pdop": pdop * 0.01}
    if (cls, mid) == NAV_ATT and len(p) >= 32:
        itow, _v, roll, pitch, head, aroll, apitch, ahead = struct.unpack_from("<IB3xiiiIII", p, 0)
        return {"type": "ATT", "itow": itow, "roll": roll * 1e-5, "pitch": pitch * 1e-5, "heading": head * 1e-5,
                "heading_acc": ahead * 1e-5}
    if (cls, mid) == ESF_STATUS and len(p) >= 16:
        return {"type": "ESF", "fusion": p[12], "sensors": p[15]}
    if (cls, mid) in (ACK_ACK, ACK_NAK) and len(p) >= 2:
        return {"type": "ACK" if mid == 0x01 else "NAK", "of": (p[0], p[1])}
    return None


class Parser(object):
    """Feed raw bytes from the port; get back decoded NMEA and UBX messages, in order."""

    def __init__(self):
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            b = self.buf
            i_u = b.find(SYNC)
            i_n = b.find(b"$")
            starts = [i for i in (i_u, i_n) if i >= 0]
            if not starts:
                del b[:max(0, len(b) - 1)]
                return out
            i = min(starts)
            del b[:i]
            if b[:2] == SYNC:
                if len(b) < 6:
                    return out
                n = struct.unpack_from("<H", b, 4)[0]
                if n > 4096:                              # not a real UBX frame: skip the sync bytes
                    del b[:2]
                    self.bad += 1
                    continue
                if len(b) < 8 + n:
                    return out
                frame = bytes(b[:8 + n])
                if checksum(frame[2:6 + n]) != frame[6 + n:8 + n]:
                    del b[:2]
                    self.bad += 1
                    continue
                del b[:8 + n]
                m = parse_ubx(frame[2], frame[3], frame[6:6 + n])
                if m:
                    out.append(m)
            else:
                j = b.find(b"\n")
                if j < 0:
                    if len(b) > 200:
                        del b[:1]
                        continue
                    return out
                line = bytes(b[:j]).decode("ascii", "replace")
                del b[:j + 1]
                m = parse_nmea(line)
                if m:
                    out.append(m)
                elif line.startswith("$") and "*" in line and not nmea_checksum_ok(line.strip()):
                    self.bad += 1


# ------------------------------------------------------------------------------------------- test messages
def make_pvt(lat, lon, speed=0.0, head_mot=0.0, head_veh=0.0, head_veh_ok=False, fix=3, sats=14, hacc_m=1.2,
             utc=(2026, 12, 16, 12, 0, 0), itow=0, head_acc=2.0, nano=0):
    p = bytearray(92)
    flags = 0x01 | (0x20 if head_veh_ok else 0)
    struct.pack_into("<IHBBBBBBIiBBBBiiiiIIiiiiiIIH", p, 0, itow, utc[0], utc[1], utc[2], utc[3], utc[4], utc[5],
                     0x07, 30, nano, fix, flags, 0, sats, int(round(lon * 1e7)), int(round(lat * 1e7)), 50000, 47000,
                     int(hacc_m * 1000), 2000, 0, 0, 0, int(speed * 1000), int(round(head_mot * 1e5)), 300,
                     int(head_acc * 1e5), 120)
    struct.pack_into("<i", p, 84, int(round(head_veh * 1e5)))
    return ubx(*NAV_PVT, payload=bytes(p))


def make_att(heading, acc=1.5, itow=0):
    return ubx(*NAV_ATT, payload=struct.pack("<IB3xiiiIII", itow, 0, 0, 0, int(round(heading * 1e5)), 50000, 50000,
                                             int(acc * 1e5)))


def make_esf(fusion):
    p = bytearray(16)
    p[12] = fusion
    p[15] = 3
    return ubx(*ESF_STATUS, payload=bytes(p))


def make_nmea(body):
    x = 0
    for ch in body:
        x ^= ord(ch)
    return ("$%s*%02X\r\n" % (body, x)).encode()

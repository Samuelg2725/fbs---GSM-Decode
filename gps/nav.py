"""Heading, true bearings and map maths shared by the GPS reader, the locate tool and the dashboard.

Angles: degrees clockwise from true north. A DF bearing is relative to the antennas:
  one blade (2 antennas): -90..+90 from broadside, and the source can equally be BEHIND (mirror: 180 - b), so each
                          reading gives two possible true bearings until the rig moves.
  array (3 blades):       0..360 from the array's own 0 (no mirror).
The offsets say where the antennas' 0 points relative to the vehicle's front (clockwise), so
  true = vehicle heading + offset + bearing."""
import json
import math
import os
import time

EARTH_R = 6371000.0
STATE = "gps.json"          # in ~/field: written by gps/reader.py once a second
FIXES = "df_fixes.csv"      # in ~/field: every DF reading with where the rig was and which way it faced
FIX_HDR = ("utc,target,source,lat,lon,h_acc_m,speed_mps,heading_deg,heading_src,offset_deg,rel_bearing,"
           "true_bearing,true_back,confidence\n")

MOVING_MPS = 2.0            # course over ground is the heading only when moving at least this fast
SETTINGS_DEFAULT = {"df_offset": 0.0, "array_offset": 0.0, "manual_heading": None, "auto": True}


def wrap360(a):
    return a % 360.0


def wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


def gps_settings(field):
    """The "gps" section of the dashboard settings (offsets, manual heading), with defaults."""
    out = dict(SETTINGS_DEFAULT)
    try:
        with open(os.path.join(field, "dash_settings.json")) as fh:
            out.update((json.load(fh) or {}).get("gps") or {})
    except (OSError, ValueError):
        pass
    return out


def read_state(field, max_age=5.0):
    """The reader's latest state, or None when it is missing or older than max_age seconds."""
    try:
        with open(os.path.join(field, STATE)) as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return None
    if max_age is not None and time.time() - float(st.get("t") or 0) > max_age:
        return None
    return st


def pick_heading(pvt, att=None, fusion=None, manual=None):
    """Which way the vehicle faces, best source first -> (deg, source, accuracy_deg) or (None, reason, None).
      fused   : the F9R's dead-reckoning heading (IMU + GNSS), good when parked once it has been calibrated
      course  : direction of travel, only while moving (assumes driving forwards)
      manual  : typed in on the DF page (from a compass) - for a rig standing still without fusion"""
    if pvt and pvt.get("head_veh_ok") and fusion == 1:
        if att:
            return wrap360(att["heading"]), "fused", att.get("heading_acc")
        return wrap360(pvt["head_veh"]), "fused", pvt.get("head_acc")
    if pvt and pvt.get("fix_ok") and (pvt.get("speed_mps") or 0) >= MOVING_MPS:
        return wrap360(pvt["head_mot"]), "course", pvt.get("head_acc")
    if manual is not None and manual != "":
        try:
            return wrap360(float(manual)), "manual", None
        except (TypeError, ValueError):
            pass
    if not pvt or not pvt.get("fix_ok"):
        return None, "no GPS fix", None
    return None, "standing still - no heading (drive a little to calibrate, or type one in)", None


def true_bearings(rel, heading, offset, ambiguous):
    """-> (true, back): back is the mirror for a 2-antenna reading (None for the array)."""
    if heading is None or rel is None:
        return None, None
    t = wrap360(heading + offset + rel)
    b = wrap360(heading + offset + 180.0 - rel) if ambiguous else None
    return t, b


# ------------------------------------------------------------------------------------------- map maths
def enu(lat0, lon0, lat, lon):
    """Metres east / north of (lat0, lon0) - flat-earth, fine over tens of km."""
    x = math.radians(lon - lon0) * EARTH_R * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * EARTH_R
    return x, y


def latlon(lat0, lon0, x, y):
    return lat0 + math.degrees(y / EARTH_R), lon0 + math.degrees(x / (EARTH_R * math.cos(math.radians(lat0))))


def bearing_to(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing from point 1 to point 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return wrap360(math.degrees(math.atan2(y, x)))


def distance(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def destination(lat, lon, brg, dist_m):
    p1, l1, b, d = math.radians(lat), math.radians(lon), math.radians(brg), dist_m / EARTH_R
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180

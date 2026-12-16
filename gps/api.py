"""Front door to gps/: position, heading, true bearings and "where is it?".

    import gps.api as GPS

    p = GPS.Parser(); msgs = p.feed(bytes_from_port)        -> decoded u-blox UBX / NMEA messages
    GPS.find_port()                                         -> the ZED-F9R's serial device, or None
    GPS.state(field_dir)                                    -> the reader's latest fix + heading (gps.json)
    GPS.heading(pvt, att, fusion, manual)                   -> (deg, source, accuracy)
    GPS.true_bearings(rel, heading, offset, ambiguous)      -> (true, mirror)
    GPS.locate(fixes)                                       -> best-fit transmitter position from bearings
    GPS.bearing_to / distance / destination                 -> map maths

Needs only Python 3 and numpy (locate)."""
from gps.locate import load as load_fixes, solve as locate, kml   # noqa: F401
from gps.nav import (bearing_to, destination, distance, pick_heading as heading,  # noqa: F401
                     read_state as state, true_bearings, wrap180, wrap360)
from gps.reader import Tracker, find_port                # noqa: F401
from gps.ublox import CONFIG, Parser, valset             # noqa: F401

__all__ = [
    "CONFIG", "Parser", "Tracker", "bearing_to", "destination", "distance", "find_port", "heading", "kml",
    "load_fixes", "locate", "state", "true_bearings", "valset", "wrap180", "wrap360",
]

# gps/ - position and heading (SparkFun ZED-F9R), compass bearings, "where is it?"

A DF bearing on its own is relative to the antennas ("40° right of straight ahead"). With the ZED-F9R the rig
knows where it is and which way it faces, so every reading becomes a compass bearing on a map, and readings
taken from different places can be crossed to put the transmitter on the map.

## Set-up
1. Plug the ZED-F9R's USB-C into the **mini PC** (not the Pi). Put its GPS antenna where it sees the sky (roof).
2. Fix the board firmly to the vehicle, flat (it has motion sensors).
3. Once: `sudo sh setup/modem_ignore.sh` (keeps ModemManager away from it).
4. The dashboard starts the reader by itself (DF page, **GPS and heading** card). Drive a few minutes with some
   turns: the board calibrates its sensors and from then on also knows its heading when parked.
5. On the DF page set **Antennas' 0° vs vehicle front**: 0 if the two antennas are side by side across the roof
   and the DF's 0° (straight ahead) is the vehicle's front; 90 if it faces right, and so on. Check it once on a
   mast you know: the compass bearing should point at it.

## Commands

| I want to… | Command |
|---|---|
| Run the reader by hand | `sudo python3 gps/reader.py` (`--port /dev/ttyACM0` if it is not found) |
| Try it without the board | `python3 gps/reader.py --sim` (a made-up drive) |
| List what has readings with a position | `python3 gps/locate.py --list` |
| Where is it? | `python3 gps/locate.py --target "LTE EARFCN 6300 PCI 21"` (`--since 30` = last 30 min) |
| Self-tests | `python3 -m tests gps locate` |

## Code

| File | What it does |
|---|---|
| `reader.py` | Reads the board, writes `gps.json`, adds position and compass bearing to every DF reading |
| `ublox.py` | u-blox UBX / NMEA message decoding and the board's settings |
| `nav.py` | Heading choice, true bearings, map maths |
| `locate.py` | Puts the transmitter on the map from many bearings (best fit, 95% area, KML) |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

## Files (in ~/field)

| File | What |
|---|---|
| `gps.json` | the latest fix, position, heading and where the heading came from (once a second) |
| `gps_track.csv` | the rig's track |
| `df_fixes.csv` | every DF reading (one blade and array) with the rig's position, heading and the compass bearing |
| `locate.json`, `locate.kml` | the last "where is it?" answer; open the .kml in Google Earth / My Maps |

## How it works
- `ublox.py` decodes UBX NAV-PVT (position, course, fused heading), NAV-ATT, ESF-STATUS and NMEA GGA/RMC, and
  builds the CFG-VALSET messages that switch them on (RAM + battery-backed RAM only, never flash).
- Heading, best first: **fused** (GPS + motion sensors, also parked once calibrated), **course** (direction of
  travel above 2 m/s), **manual** (typed in on the DF page).
- `reader.py` watches `df.csv` and `array_df.csv` and gives each new reading the position and heading at its
  time (interpolated), with the compass bearing. One blade can't tell in front from behind, so it also writes the
  mirror direction; the array gives one direction.
- `locate.py` searches for the point that best fits all the compass bearings (each one-blade reading counts for
  whichever of its two directions fits; wild readings are capped, not trusted), with a 95 % area. Needs readings
  from places at least ~60 m apart; best from two sides at a wide angle.

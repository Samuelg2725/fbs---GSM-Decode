# dashboard/ - the web dashboard (mini PC)

One web page to run the whole rig, served by the mini PC and opened in a browser on the Mac (no internet needed):

    http://revector-pc.local:8000          (or http://10.1.0.51:8000)

It runs as the service `fbs-dashboard` and starts at power-on. It does no radio work itself: it starts the tools
(the same commands you can type) as separate processes, reads what they write in `~/field/`, and shows it.

| Command | What it does |
|---|---|
| `sudo systemctl restart fbs-dashboard` | Restart it (after a `git pull`) |
| `journalctl -u fbs-dashboard -f` | Its log |
| `sudo sh setup/dashboard_service.sh` | Install the service (once, and again after the files moved into folders) |
| `sudo python3 dashboard/server.py` | Run it by hand instead (stop the service first) |

## Pages

Eight pages; **Clear page** / **Clear all** (top right) clear the tables for good (targets, learned gains and files
are kept; a cell comes back only when it is heard again); the top bar on every page shows the targets heard, the modems, **what the blade is doing** (idle /
decoding / DF / Wi-Fi - with a stop button; it does one thing at a time, so pressing DF while it decodes asks
"stop decoding and DF this?"), the **mini PC** (CPU %, a bar per CPU thread, temperature, power) and the **Pi** (CPU
%, temperature), and **target found: Ask / Auto decode / Auto DF** (ask = pop-up; auto decode = every match goes on
the decode list; auto DF = DF the first one found, later ones wait - their pop-up offers the switch). Old addresses (`#modems`, `#system`, `#files`, ...) still open the right tab.

| Page | What it is for |
|---|---|
| Targets (opens first) | ONE place per target: click a target and the top of the page shows its modems (what they scan for it, what they hear), its SDR decode (full identity, timings, alerts) and its DF (bearing, compass) with DF it / Decode it buttons. Below: the target list, Add targets (form, import, automatic settings). **Modems follow the targets** (`modems/plan.py`): the modems scan the targets' networks and bands. Per target: which modem scan looks for it, modem dBm vs SDR dBm, links to its cells / decode / DF. A red pop-up (with a beep) on every page when a target is heard Start / stop the modems and Stop everything are at the top |
| Cells | ONE table of every 2G / 3G / 4G / 5G cell the modems or the SDR hear; Decode and DF buttons per cell. **SDR dBm** = the blade's power on the modem's scale, next to the modem's power: the cell's own RSRP measured from its reference signals (4G, when the decode service has it), else the channel level (marked *); minus the gain and the band's learned offset |
| DF | Direction finding with one blade (two antennas): live bearing, confidence, clone flag; with the GPS (ZED-F9R) the compass bearing, the **GPS and heading** card (fix, heading, antenna offsets) and **Where is it?** (crosses the compass bearings on a small map) |
| Decode | The decode service: one blade decoding many cells in turn, its watch list and visit history. 4G decodes as the LTE scan does: both antennas always, each channel recorded at its cell's width (up to 30.72 Msps for 20 MHz), gain levelled before every decode, unidentified cells retried every visit. A failed decode says why in the visit log |
| Wi-Fi | Access points and the single-channel watch, with DF on a device |
| Modems | The modem slots (for now Calyx 1 = 2G + 3G + 4G, Quectel = 5G + 4G, Calyx 2 off), start / stop, the modem box (Pi) link, and what they scan for the targets |
| Rig | Tabs: **Rig check** - Every part of the rig green / amber / red with what to do: blades (USB 3? two on one USB controller? blade temperature), modems (plugged in, still finding cells?), the Pi (answering, clock, temperature), disk, temperature, CPU load (one core flat out = a single-threaded decoder, normal), Pi power (under-voltage), tools that crashed, srsRAN / GNU Radio installed. Only reads. **Test blades** opens each free blade once with `bladeRF-cli` and reads back its clock source, clock out and RF chip temperature. The menu badge shows the number of problems. The **Self-healing** card (on/off switch) lists the fixes the rig made by itself (see `api/heal.py`) **System** - htop-style: CPU per core, temperatures, memory, processes, each tool's CPU; CPU boost and power profile switches (the fan is run by the PC's own firmware: if it runs hot, set the BIOS fan mode) |
| Array (3 blades) | The 4-antenna array: blade roles, check, calibration steps, bearings (off until 3 blades are plugged in) |
| Settings | Tabs: **Settings** - A job for each BladeRF (by serial) and LimeSDR (a Lime with a job takes those tools off the blade), region, decode defaults, learned gains, modem box address, automatic actions, look **Files / logs** - pcaps, recordings, IQ, logs, CSVs: download or delete **Manual scans / tools** - Every scan and check tool with its options |

The old single-file page is still at `/classic`.

## The code

| File / folder | What it holds |
|---|---|
| `server.py` | The web server: serves `web/`, answers `/api/v2/...`, starts the supervisor |
| `supervisor.py` | Starts and stops the tools (one log each in `~/field/dashboard_logs/`); stops tools an earlier dashboard left behind |
| `tools.py` | The list of tools the dashboard can start and how each command line is built |
| `api/` | The page's data and buttons, one file per section (cells, modems, decode, targets, array, rig check, system, files ...); `api/routes.py` is the entry |
| `logs/` | Reads the tools' own output back into tables (per technology), timings and results |
| `status.py`, `stats.py`, `recording.py`, `state.py` | Classic page state, mini PC numbers, field recordings, shared settings |
| `decode_service.py` | The decode service (one blade, many cells) - started from the Decode page |
| `sysmon.py` | The numbers for the System page, read from Linux |
| `terminal.py` | A read-only live screen in a terminal (modem pick + SDR decode + DF) |
| `classic_page.py` | The old page (`/classic`) |
| `web/` | The page: `index.html`, `app.css`, `js/` (core, table, shell, shared) and `js/pages/` (one file per page). Plain JavaScript, no libraries |

### Without the web page: three terminals (modem → SDR → DF, three terminals)

The modem finds every cell fast, picks the strongest decodable one, and hands it to the SDR; the SDR decodes it
and direction-finds it; a dashboard shows the lot on one screen. Each runs in its own terminal, from `~/fbs-upload`:

| Terminal | Command | Does |
|---|---|---|
| 1 — discover + pick | `sudo python3 modems/calyx_scan.py --loop --pick` | scans all bands over and over, writes the strongest cell to `~/field/df_target.json` |
| 2 — decode + DF | `sudo python3 df/blade.py --watch-target ~/field/df_target.json --spacing 0.18 --average 5` | follows that pick, re-targeting automatically when it changes |
| 3 — dashboard | `python3 dashboard/terminal.py` | one live screen: target, SDR-decode match, bearing + confidence, clone flag, cells heard |

`--pick 6175:181` forces one cell instead of the strongest; `--lock` holds the first pick for the whole run;
`--relock-margin 6` sets how many dB stronger another cell must be before it switches (default 6); `--pick-floor
-110` ignores cells too weak for the SDR to decode. The dashboard takes `--dir` (default `~/field`),
`--interval` (default 0.5 s) and `--rows`.

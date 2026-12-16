# FBS rig - find, identify and direction-find mobile cells (and Wi-Fi)

A field rig for spotting fake base stations. It finds every 2G / 3G / 4G / 5G cell around it, reads each cell's
identity (operator, area code, Cell ID), and gives a bearing to a chosen cell - flagging when the same identity is
heard from two directions (a clone). It also lists Wi-Fi access points and devices and can direction-find them.

| Part | Job |
|---|---|
| **Mini PC** (`revector-pc`, 10.1.0.51) | Runs the dashboard and the BladeRF tools. Open `http://revector-pc.local:8000` on the Mac |
| **Raspberry Pi 5** (`fbs-pi`, 10.1.0.52) | The modem box: runs the modems (`pi/agent.py`, port 8010) |
| **Modems** - 2 x Calyx ALA440, 1 x Quectel RG255C | Find cells fast, like a phone, with no SIM (2G / 3G / 4G; 5G) |
| **BladeRF 2.0 micro** | Decodes cells (SDR) and does direction finding on its two antennas. Three blades = the 4-antenna array |

How it fits together: the modems list the cells -> the dashboard joins them into one Cells table -> the decode
service (one blade) reads each cell's identity -> the DF points a blade at one cell -> targets can do this
automatically. Everything is saved in `~/field/` (CSV files, pcap files for Wireshark, IQ recordings, logs).

## Everyday use

Open the dashboard: **http://revector-pc.local:8000** (or http://10.1.0.51:8000). Everything can be started and
stopped from there; `dashboard/README.md` explains each page.

After pulling new code, on the mini PC:

```bash
cd ~/fbs-upload && git pull
```

```bash
sudo systemctl restart fbs-dashboard
```

```bash
sh setup/update_pi.sh revector@10.1.0.52
```

## Running a tool by hand

Every tool still runs on its own from a terminal on the mini PC (stop the matching job on the dashboard first -
only one program can use a blade at a time):

```bash
cd ~/fbs-upload
export LD_LIBRARY_PATH=/usr/local/lib
python3 lte/decode.py --earfcn 6300
```

- Add `--help` to any command to see every option.
- Many tools take `--selftest`: it checks the processing on made-up signals, no radio needed.
  `python3 -m tests` runs all of them (`python3 -m tests quick` skips the slow ones).
- Ctrl-C stops a tool cleanly and prints its summary table.
- Each folder's README lists its commands.

## What is where

Each folder below `dashboard/` is a library with an `api.py` (its plain calls) that another program or
project can use on its own: see [docs/LIBRARIES.md](docs/LIBRARIES.md).

| Folder | What is in it | README |
|---|---|---|
| `dashboard/` | The web dashboard: server, its API (`api/`), the page (`web/`), the decode service | [dashboard](dashboard/README.md) |
| `df/` | Direction finding: one blade (2 antennas) and the 3-blade, 4-antenna array | [df](df/README.md) |
| `gps/` | Position + heading from the ZED-F9R: compass bearings on every DF reading, "where is it?" | [gps](gps/README.md) |
| `lte/` | 4G: decode, track a carrier, MIB stream, neighbour lists, interference cancellation | [lte](lte/README.md) |
| `nr/` | 5G: decode, track | [nr](nr/README.md) |
| `gsm/` | 2G: scan, track, two antennas, neighbour lists | [gsm](gsm/README.md) |
| `umts/` | 3G: decode | [umts](umts/README.md) |
| `wifi/` | Wi-Fi: access points, one-channel watch | [wifi](wifi/README.md) |
| `modems/` | The Calyx and Quectel modems: scans, lock, timing, the modem doctor | [modems](modems/README.md) |
| `pi/` | The modem box agent (Raspberry Pi) | [pi](pi/README.md) |
| `sdr/` | The radios: BladeRF and LimeSDR capture, nonstop IQ stream, HackRF, IQ files | [sdr](sdr/README.md) |
| `tools/` | Checks you run by hand: modem vs SDR, antenna check, rig watch, the library layer check | [tools](tools/README.md) |
| `core/` | Shared helpers: tables and colours, pcap writer, frequencies, learned gains, the decoder → DF target file |
| `tests/` | `python3 -m tests`: every self-test in one run, plus the check of each library's `api.py` | | [core](core/README.md) |
| `setup/` | Install and service scripts (mini PC and Pi) | [setup](setup/README.md) |
| `native/` | Our C / C++ additions to srsRAN (built by `setup/ubuntu.sh`) | [native](native/README.md) |
| `docs/` | `LIBRARIES.md` (the libraries, their APIs and how to reuse them), `HANDOVER.md` (state of the project, decisions, next steps), `NOTES.md` (test findings), `system_spec_3blade.md` (array hardware) | |
| `third_party/` | pycrate (3G message decoding), bundled because the rig is offline in the field | |

`webdash.py` at the top is only the old name of the dashboard, kept so a dashboard service set up before the
files moved still starts. Run `sudo sh setup/dashboard_service.sh` once and it is no longer used.

## Setting up a new machine

| Machine | Command (from `~/fbs-upload`) |
|---|---|
| Mini PC: everything (BladeRF, GNU Radio + gr-gsm, srsRAN with our patch) | `bash setup/ubuntu.sh` |
| Mini PC: dashboard at power-on | `sudo sh setup/dashboard_service.sh` |
| Mini PC: give the Pi its clock | `sudo sh setup/timeserver.sh` |
| Pi: the modem box | `sudo sh setup/pi.sh` |

Details: `setup/README.md` and `native/README.md`.

## Output files (`~/field/`)

| File / folder | What it holds |
|---|---|
| `*_cells.csv` | Cells found by each tool (`lte_cells.csv`, `nr_cells.csv`, `umts_cells.csv`, `modem_cells.csv`, ...) |
| `pcap/` | Every decoded message, opens in Wireshark (see `core/README.md`) |
| `df.csv`, `df_bursts.csv` | Every bearing, tagged with what it points at |
| `iq/` | Raw IQ recordings (SigMF) |
| `dashboard_logs/` | Each tool's full output when started from the dashboard |
| `dash_settings.json`, `targets.json`, `decode_watch.json`, `array.json` | Dashboard settings and lists |

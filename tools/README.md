# tools/ - tests and checks you run by hand

| File | What it does |
|---|---|
| `compare_scan.py` | Modem and SDR scan at the same time; one table compares what each found |
| `sync_check.py` | Modem and SDR on the same cell at the same time, both outputs live |
| `spectrum_check.py` | Antenna check: signal power per band, no decoding |
| `rig_watch.py` | Soak test on the mini PC: prints a line whenever the Pi link, a modem, a job or an address changes |
| `power_match.py` | How well the SDR's power matches the modem's: offset per band and per gain step, and the error left (`--last 30` lists pairs). Fill it with the Decode page's power test |
| `check_layers.py` | Checks that every library only imports from lower layers (`docs/LIBRARIES.md`); part of `python3 -m tests` |

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option. Ctrl-C stops a tool cleanly and prints its summary.

| I want to… | Command |
|---|---|
| Check signal per band (no decoding) | `python3 tools/spectrum_check.py` |
| Compare antennas one after another (same gains) | `python3 tools/spectrum_check.py --antennas whip panel` |
| Watch the whole rig during a test | `python3 tools/rig_watch.py` (log: `~/field/rig_watch.log`) |
| …and keep it running if SSH drops | `nohup python3 tools/rig_watch.py > /dev/null 2>&1 &` |

#### Modem and SDR at the same time: `tools/compare_scan.py`

    sudo python3 tools/compare_scan.py                       # add --dual for both antennas
    python3 lte/decode.py --uk                         # SDR alone: every UK LTE carrier (20 EARFCNs), blind

The modem keeps scanning all LTE bands over and over while the SDR goes once through every carrier
(the UK list plus every EARFCN the modem reports). At the end, one table lists every cell either of them found,
with both Cell IDs: both / modem only / SDR only / different ID. Only this run's results count.
It is saved as ~/field/compare_<time>.csv.

#### Modem and SDR on the same cell at the same time: `tools/sync_check.py`

    sudo python3 tools/sync_check.py --cells 6300:21 6400:1 223:21 9360:236     # or --earfcn ...; add --dual etc.

For each target the modem locks onto it while the SDR decodes it, both shown live: the modem's steps (lock, camp,
Cell ID, TAC, signal RSRP/RSRQ/SINR) and the SDR's normal output (search, decode, reasons for failures). Then a
side-by-side block per target (same / different / only one of them) and a summary table at the end.
`--quiet-sdr` hides the SDR's own lines. Results: ~/field/sync_check.csv.

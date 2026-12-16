# gsm/ - 2G (GSM) scanning, tracking and neighbour lists

Uses GNU Radio and gr-gsm (installed by `setup/ubuntu.sh`). Results: tables on screen, CSV files in `~/field/`, and
every decoded message in a pcap file in `~/field/pcap/` (Wireshark).

| File | What it does |
|---|---|
| `scan.py` | Scan a band or channels for cells (operator, LAC, Cell ID); with one `--arfcn`, track that cell |
| `dual.py` | The same with both antennas (RX1 and RX2 at different gains) |
| `neighbours.py` | Which channels each cell tells phones to measure (System Information 2 / 2bis / 2ter) |
| `freqlist.py` | Decoder for GSM frequency lists (used by `neighbours.py`) |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option, `--selftest` (where offered) to check it on made-up signals with no radio. Ctrl-C stops a tool cleanly and prints its summary.

## Commands

| I want to… | Command |
|---|---|
| Find every cell in the 900 MHz band (~4 min) | `python3 gsm/scan.py --band 900` |
| Find every cell in the 1800 MHz band | `python3 gsm/scan.py --band 1800` |
| Check specific channels | `python3 gsm/scan.py --arfcn 1 6 13 22 114` |
| Scan in chunks (lower memory) / old single pass | `python3 gsm/scan.py --band 1800 --chunk 120` / `--chunk 0` |
| Repeat the scan until Ctrl-C | `python3 gsm/scan.py --band 900 --passes 0` |
| Track one cell continuously | `python3 gsm/scan.py --arfcn 13` |
| Track one cell with both antennas | `python3 gsm/dual.py --arfcn 13` |
| Read a cell's neighbour list | `python3 gsm/neighbours.py --arfcn 13` |

#### Scan (`gsm/scan.py --band …` or several `--arfcn`)
Visits each channel in turn (1-124 first, then 975-1023); a live line shows which ARFCN it is checking. Channels with no GSM signal are left after 1.2 s; a channel with a cell is held
until its Cell ID is decoded (up to 2.5 s). Every channel gets a fresh decoder, which keeps the scan reliable.

Useful options: `--passes 0` (repeat until Ctrl-C), `--verbose` (also list empty channels),
`--csv ~/field/scan.csv` (save the results).

#### Track one cell (`gsm/scan.py --arfcn N`)
Prints every Cell-ID broadcast (a cell sends it about once a second) and, on exit, a summary: broadcasts
decoded and missed, percentage caught, longest gap and signal level. The summary is also added to
`~/field/track_summary.csv`. Use `--label NAME` to name the run.

#### Two antennas (`gsm/dual.py`)
RX1 and RX2 listen to the same channel at different gains (default 20 dB and 40 dB). A strong cell that
overloads the high-gain antenna is still decoded on the low-gain one, and a weak cell is picked up by the
high-gain one. Each decode is tagged **[RX1+RX2]**, **[RX1 only]** or **[RX2 only]**.
`--levels` shows both antennas' signal levels (and warns about clipping).

#### Neighbour lists (`gsm/neighbours.py`)
Shows the channels each cell tells phones to measure. `--follow` visits every listed channel in turn.
Operators usually list their whole channel block, so most listed channels have no cell.

#### Gain
The default gain is **20 dB**. Higher gain (e.g. 40) overloads the radio near strong cells and loses decodes.
If a strong neighbouring channel causes trouble, `--bw 300e3` narrows the radio's filter.

## Example output

```
== GSM cells found: 7   (1 pass(es), 257 s) ==========================
+-------+-------+----------+---------+-------+---------+-------+------+
| ARFCN |   MHz | Operator | MCC-MNC |   LAC | Cell ID | Power | Seen |
+-------+-------+----------+---------+-------+---------+-------+------+
|     1 | 935.2 | Vodafone | 234-15  |    98 |   16631 |   -66 |  1/1 |
|    13 | 937.6 | Vodafone | 234-15  |    98 |     942 |   -29 |  1/1 |
|   119 | 958.8 | O2       | 234-10  | 22860 |   22679 |   -33 |  1/1 |
...
```

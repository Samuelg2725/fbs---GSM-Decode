# lte/ - 4G (LTE) cell decoding and tracking

Finds every cell (PCI) on each carrier and reads its identity (operator, TAC, eNB, sector, Cell ID) with srsRAN 4G
built with our patch (`native/srsran/`, built by `setup/ubuntu.sh`).

| File | What it does |
|---|---|
| `decode.py` | The LTE decoder: record, find every PCI, decode MIB + SIB1; `--df-target` writes the DF handover file |
| `track.py` | Stay on one carrier and watch every cell on it come and go; saves raw IQ |
| `mib_stream.py` | Every MIB of every cell on one carrier, each with its exact time |
| `neighbours.py` | Neighbour lists from the system information (SIB4 / 5 / 6 / 7 / 24) |
| `cancel.py` | Interference cancellation: remove a decoded cell to find the weaker ones under it |
| `rsrp.py` | One cell's own power (RSRP) from its reference signals, even under a stronger cell - the SDR side of the modem power match (`python3 lte/rsrp.py` self-test) |
| `fastsync.py` | Faster drop-in cell search (`python3 lte/fastsync.py` checks it matches the original, ends with OK) |
| `iq_export.py` | Turn the tracker's IQ recordings into decoder-ready files, one per cell |
| `sync.py`, `cellid.py`, `coding.py`, `pci_search.py`, `sib1.py` | The LTE signal-processing library (cell search, PBCH, coding, SIB1) |
| `hackrf_decode.py` | Capture one LTE carrier on a HackRF One and print the cell identity |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option, `--selftest` (where offered) to check it on made-up signals with no radio. Ctrl-C stops a tool cleanly and prints its summary.

## Commands

| I want to… | Command |
|---|---|
| Decode carriers by frequency | `python3 lte/decode.py --freq-mhz 806 816 952.5` |
| Decode carriers by channel number | `python3 lte/decode.py --earfcn 6300 6400 3725 223` |
| Decode with both antennas (combined per cell) | `python3 lte/decode.py --freq-mhz 816 --dual` |
| Look for the cells a phone lists (EARFCN:PCI,PCI) | `python3 lte/decode.py --cells 6175:216,272 1617:389` |
| Decode only one cell | `python3 lte/decode.py --cells 6225:320 --only` |
| …and keep repeating until Ctrl-C | `python3 lte/decode.py --cells 6225:320 --only --loop` |
| Read neighbour lists (SIB4/5) | `python3 lte/decode.py --earfcn 6300 --neighbours` |
| Time each cell's decode (MIB+SIB1) | add `--timing` |
| Write a direction-finding handover file | `python3 lte/decode.py --earfcn 6300 --dual --df-target ~/field/df_target.json` |
| Watch every cell on one carrier, saving raw IQ | `python3 lte/track.py --earfcn 6400` |
| …the same with both antennas (for DF) | `python3 lte/track.py --earfcn 6400 --dual` |
| Every MIB with its exact time | `python3 lte/mib_stream.py --earfcn 1363` |

## How the decoder works

`lte/decode.py` records each carrier, searches for every cell (PCI) on it, and decodes each one with srsRAN.
It automatically:

- adjusts the gain for each band (800 MHz and 2100 MHz need very different gains);
- searches again for weaker cells on the same carrier;
- tries the other sectors of every mast it decodes (they share the mast's timing, so they can be decoded
  even when their own sync signal is too weak to detect);
- records again at a higher sample rate for 15 MHz and 20 MHz wide cells.

Two techniques get weak cells that srsRAN alone cannot:

- **SIB1 combining** (in the srsRAN patch): a cell repeats the same SIB1 every 20 ms in four redundancy versions.
  Stock srsRAN decodes each transmission on its own; the patched decoder adds up the control channel and the
  SIB1 data over the repeats. Measured with srsRAN's own test signals: stock srsRAN stops decoding about 3-4 dB
  earlier (1 s recordings: stock 0 of 3 at a noise level where the patched decoder gets 3 of 3).
- **Interference cancellation** (`lte/cancel.py`): every cell whose signals can be rebuilt is removed from the
  recording - reference signals and sync signals (from the PCI), the MIB channel (from its decoded MIB) and, for
  decoded cells, the whole SIB1 subframe (rebuilt by srsRAN's own transmitter code, `sib1_regen`). The cleaned
  recording is searched again and the remaining cells retried, in rounds. This is what decodes cells hidden under
  a stronger cell - including frame-synchronised cells, whose MIB and SIB1 are sent on exactly the same resource
  elements. Measured with srsRAN test cells carrying real SIB1s: a synchronised cell 10-20 dB weaker than the
  decoded one is fully decoded after cancellation and not at all before; cells with different timing likewise.
  User traffic of the strong cell cannot be rebuilt, so on a busy carrier the gain is smaller. `--no-cancel` turns
  it off. The line `frame timing (ms into the 10 ms frame)` shows which cells are synchronised.

With `--cells EARFCN:PCI,PCI …` (for example copied from a phone's network-monitor app) every listed PCI is
looked for directly, even when the search does not find it: knowing the PCI, its sync signal is added up over
the whole recording, which finds cells several dB weaker than the blind search. A "Cell list check" table at
the end shows which of the listed cells were decoded.

Results go to `~/field/lte_cells.csv`. Useful options: `--dual` (both antennas), `--secs 2` (longer recording
for weak sectors), `--no-auto-gain --gain N`.

#### Tracking one carrier (`lte/track.py`)
Stays on one EARFCN and repeats: record → find every PCI → decode any PCI not identified yet. In a city one
EARFCN carries many cells (different PCIs); this shows them all as they come and go. Like `decode.py` it records
at the cell's own width once the MIB gives it (up to 30.72 Msps for 20 MHz), levels the gain before every
recording it decodes, and retries an unidentified cell every cycle (`--max-tries 10`, then every `--slow-every`
cycles). The decode service on the dashboard runs this for every 4G channel on its list:

```
14:02:11.120  NEW PCI 117 (strength 9, weak-cell search)
           PCI 117 decoded  Cell ID 4968730 (eNB 19409, sector 26)  TAC 57379  Vodafone 234-15   [weak-cell search]
14:02:11.400  #12   2.6s  gain 20 -21 dBFS  PCI 1 O2 138630264 [22]  PCI 117 Vodafone 4968730 [9]  PCI 0 O2 138630254 [sector]   IQ saved
14:02:20.700  PCI 117 (Vodafone 4968730) not heard for 3 cycles
```

- **Raw IQ** is saved in `~/field/iq/` (SigMF: `.sigmf-data` 16-bit I/Q + `.sigmf-meta` JSON) whenever a new
  PCI appears (`--save-iq all` saves every cycle, `none` saves nothing). The `.sigmf-meta` file lists every PCI
  in the recording with its subframe-0 sample position, frame length, frequency offset and identity, so each
  cell can be picked out of the shared channel later. With `--dual` each sample holds RX1 and RX2 together
  (same tuner, so the phase between antennas is kept). One second is 61 MB (123 MB with two antennas);
  the oldest recordings are deleted above `--iq-max-gb` (default 20).
- Cycles that only check which PCIs are present use a short 0.2 s recording (`--watch-secs`); a full 1 s
  recording is taken when something must be decoded or saved. Each line shows the record and search times.
  The radio is kept open between recordings (libbladeRF), so a watch cycle takes about 2 s; `--radio cli`
  starts bladeRF-cli for each recording instead (slower, used automatically if the radio cannot be kept open).
- 5 MHz cells (e.g. Three on 800 MHz) are decoded from a recording reduced to 7.68 Msps, the rate srsRAN
  expects for that width.
- On Ctrl-C: a table of every PCI (identity, how often heard, strength, first/last seen), plus
  `~/field/lte_track_summary.csv` and a per-cycle log `~/field/lte_track_log.csv`.

UK carriers seen during testing (EARFCN → MHz): 6175 → 793.5, 6225 → 798.5, 6300 → 806, 6400 → 816,
3501 → 930.1, 3725 → 952.5, 1363 → 1821.3, 1617 → 1846.7, 1815 → 1866.5, 76 → 2117.6, 223 → 2132.3,
347 → 2144.7. A phone network-monitor app shows which ones are used where you are.

### Every MIB with its exact time: `lte/mib_stream.py`

    python3 lte/mib_stream.py --earfcn 1363                  # every cell on the carrier, 1 s = 100 MIBs each
    python3 lte/mib_stream.py --earfcn 6225 --loop --dual    # keep going until Ctrl-C

Finds every cell on the EARFCN (lte/decode.py's decoder, Cell ID once from SIB1), lines each cell up on its own
frame timing and demodulates the MIB of every 10 ms frame on its own (srsRAN PBCH via the `mib_stream` helper,
no combining across frames). Each MIB is printed with its time to the microsecond: the recording start (Pi clock)
+ the sample position of that frame's subframe 0, so the timing between MIBs and between cells is exact to one
sample (65 ns at 15.36 Msps) and the absolute time is as good as the Pi's clock (NTP, a few ms). A cell under a
stronger one is read again with the others removed (interference cancellation) when MIBs are missed. The table
per recording gives MIBs decoded per cell and each cell's frame timing relative to the first.
Each MIB's time is taken from when the radio's samples actually arrived (the radio's start-up time is not
counted). After each `--loop` recording a "timing check" line compares the Pi clock with the cell's own frame
count (frames are exactly 10 ms apart): a few tenths of a millisecond is normal. Larger and growing usually means
the Pi clock is still being corrected by NTP: `timedatectl` should say "System clock synchronized: yes".

With `--loop`, the first recording finds the cells with the full decoder. After that, only the known cells' frame
timing is found again from their sync signals, which is quicker and works when a single MIB is too weak to find
the cell. A full search for new cells runs every 5th recording (`--full-every N`).

Output: ~/field/lte_mib_stream.csv and ~/field/pcap/lte_mib_<earfcn>_<time>.pcapng (every MIB at its exact time).
Build the helper with the srsRAN patch (see `native/README.md`).

### LTE neighbour lists: `lte/decode.py --neighbours`

    python3 lte/decode.py --uk --dual --neighbours

Each cell also tells phones about the cells around it (system information SIB4: other cells on the same
EARFCN; SIB5: other LTE EARFCNs and their PCIs; SIB6: 3G; SIB7: GSM ARFCNs; SIB24: 5G). With --neighbours every
system information message is read (1.5 s recording per carrier), a "neighbours:" line is shown under each decoded
cell, and at the end a table of every cell's lists plus a check: cells the network lists that were not decoded,
EARFCNs it lists that were not scanned, and decoded cells that no other cell lists. Results:
~/field/lte_neighbours.csv; the SIBs are in the pcap file too. Needs the srsRAN patch re-applied once:
the rebuild command in `native/README.md`.
GSM neighbour lists: `gsm/neighbours.py` (System Information 2/2bis/2ter).

`--save-failed` keeps the recording (0.5 s, both antennas) of a carrier where a cell was found but not decoded,
in ~/field/failed/, with a .json of what was found - send these to work out why a cell fails.

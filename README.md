# Cellular and Wi-Fi survey, decode and direction finding (BladeRF 2.0)

Finds the mobile-network cells and Wi-Fi networks around you, decodes their identity, and direction-finds a
chosen target:

- **GSM (2G):** channel (ARFCN), operator, LAC and Cell ID — scan a whole band, or track one cell continuously.
- **LTE (4G):** carrier, PCI, operator, TAC, eNB, sector and Cell ID — every cell the radio can hear on each
  carrier, not only the strongest.
- **5G NR:** GSCN/SSB search, PCI and beams, MIB, and for standalone cells the NR Cell ID, TAC and operator.
- **Wi-Fi:** every access point (name, BSSID, channel, security, standards, maker), and a single-channel watch
  that lists every device from its unencrypted MAC headers.
- **Direction finding:** a bearing to a chosen cell or Wi-Fi device from the BladeRF's two coherent receive
  channels, gated to one target by PCI (cell) or MAC (Wi-Fi), with a decoder-to-DF handover.

Results are printed as colour-coded tables, and saved to CSV files in `~/field/`. Every decoded message is also
saved to a **pcap file** in `~/field/pcap/` that opens in Wireshark (see "pcap files" below).

Runs on Linux with a BladeRF 2.0 micro (a LimeSDR is also supported for the decoders — see "LimeSDR").

---

## Quick start

**Every command below must be run from inside the repository folder.** The scripts live in `~/fbs-upload`, so
if you run `python3 wifi_decode.py` from your home folder you get `No such file or directory`. Each time you
open a terminal or SSH in, first run these two lines (change the path if you cloned it elsewhere):

```bash
cd ~/fbs-upload
export LD_LIBRARY_PATH=/usr/local/lib
```

`cd ~/fbs-upload` moves into the folder that holds the scripts; the `export` puts the BladeRF library on the
path. After that, run any of the commands below. To skip the two lines every time, add them to the end of
`~/.bashrc` so every new terminal starts ready.

Press **Ctrl-C** at any time: the tool stops cleanly and prints its summary table.
Add `--help` to any command to see all options. Only one tool can use the BladeRF at a time.
Add `--selftest` to most tools to check the processing on synthetic signals with no radio.

### GSM (2G)

| I want to… | Command |
|---|---|
| Find every cell in the 900 MHz band (~4 min) | `python3 gsm_arfcn_fast.py --band 900` |
| Find every cell in the 1800 MHz band | `python3 gsm_arfcn_fast.py --band 1800` |
| Check specific channels | `python3 gsm_arfcn_fast.py --arfcn 1 6 13 22 114` |
| Scan in chunks (lower memory) / old single pass | `python3 gsm_arfcn_fast.py --band 1800 --chunk 120` / `--chunk 0` |
| Repeat the scan until Ctrl-C | `python3 gsm_arfcn_fast.py --band 900 --passes 0` |
| Track one cell continuously | `python3 gsm_arfcn_fast.py --arfcn 13` |
| Track one cell with both antennas | `python3 gsm_dual.py --arfcn 13` |
| Read a cell's neighbour list | `python3 gsm_neigh.py --arfcn 13` |

### LTE (4G)

| I want to… | Command |
|---|---|
| Decode carriers by frequency | `python3 lte_decode.py --freq-mhz 806 816 952.5` |
| Decode carriers by channel number | `python3 lte_decode.py --earfcn 6300 6400 3725 223` |
| Decode with both antennas (combined per cell) | `python3 lte_decode.py --freq-mhz 816 --dual` |
| Look for the cells a phone lists (EARFCN:PCI,PCI) | `python3 lte_decode.py --cells 6175:216,272 1617:389` |
| Decode only one cell | `python3 lte_decode.py --cells 6225:320 --only` |
| …and keep repeating until Ctrl-C | `python3 lte_decode.py --cells 6225:320 --only --loop` |
| Read neighbour lists (SIB4/5) | `python3 lte_decode.py --earfcn 6300 --neighbours` |
| Time each cell's decode (MIB+SIB1) | add `--timing` |
| Write a direction-finding handover file | `python3 lte_decode.py --earfcn 6300 --dual --df-target ~/field/df_target.json` |
| Watch every cell on one carrier, saving raw IQ | `python3 lte_track.py --earfcn 6400` |
| …the same with both antennas (for DF) | `python3 lte_track.py --earfcn 6400 --dual` |
| Every MIB with its exact time | `python3 lte_mib_stream.py --earfcn 1363` |

### 5G NR

| I want to… | Command |
|---|---|
| Scan the common UK 5G bands (n78, n28, n3) | `python3 nr_decode.py` |
| …with both antennas | `python3 nr_decode.py --dual` |
| Specific bands | `python3 nr_decode.py --bands n78 n1 n3` |
| One SSB frequency | `python3 nr_decode.py --freq-mhz 3549.12` |
| Standard sync-raster positions only (faster) | `python3 nr_decode.py --raster-only` |

### 3G UMTS

| I want to… | Command |
|---|---|
| Scan the UK 3G bands (I 2100 MHz, VIII 900 MHz) | `python3 umts_decode.py` |
| Keep scanning | `python3 umts_decode.py --loop` |
| Specific UARFCNs | `python3 umts_decode.py --uarfcn 10737 2950` |
| DF one 3G cell (UARFCN + PSC) | `python3 df_blade.py --uarfcn 10737 --psc 123 --spacing 0.1` |

### Wi-Fi

| I want to… | Command |
|---|---|
| Find access points across 2.4 and 5 GHz | `python3 wifi_decode.py` |
| Keep sweeping, both antennas | `python3 wifi_decode.py --loop --dual` |
| One band / specific channels | `python3 wifi_decode.py --bands 2.4` / `--channels 1 6 11` |
| Camp on one channel, list every device | `sudo python3 wifi_watch.py --channel 7` |
| A 5 GHz channel | `sudo python3 wifi_watch.py --channel 36 --band 5` |
| Only one access point's devices | `sudo python3 wifi_watch.py --channel 6 --bssid aa:bb:cc:dd:ee:ff` |

### Direction finding (two antennas on RX1 and RX2)

| I want to… | Command |
|---|---|
| Point at a 4G cell by channel | `sudo python3 df_blade.py --earfcn 1617 --spacing 0.19` |
| Point at a 2G / 5G cell | `sudo python3 df_blade.py --arfcn 13 --spacing 0.16` / `--nr-arfcn 628032 --spacing 0.04` |
| PCI-gated: only one 4G cell (flags a clone) | `sudo python3 df_blade.py --earfcn 6300 --pci 21 --spacing 0.18` |
| Follow a cell the decoder handed over | `sudo python3 df_blade.py --target ~/field/df_target.json --pci 21 --earfcn 6300 --spacing 0.18` |
| Follow whichever cell the modem picks (auto) | `sudo python3 df_blade.py --watch-target ~/field/df_target.json --spacing 0.18` |
| Capture at the cell's bandwidth (more pilots) | add `--bw-rb 50` (set automatically by `--target`) |
| Average over N captures / no averaging (moving) | add `--average 8` / `--average 1` |
| Print per-reading timing (capture + acquire + bearing) | add `--timing` |
| Stress/stability stats (readings, re-acquires, jitter) | printed every minute and on exit (no flag) |
| Point at a Wi-Fi AP by frequency + MAC | `sudo python3 df_blade.py --mhz 2437 --mac AA:BB:CC:DD:EE:FF --spacing 0.06` |
| MAC-gated: only one Wi-Fi device on a channel | `sudo python3 df_blade.py --channel 6 --mac AA:BB:CC:DD:EE:FF --spacing 0.06` |
| …5 GHz, saving the target's frames as IQ on lock | `sudo python3 df_blade.py --channel 36 --band 5 --mac AA:BB:CC:DD:EE:FF --spacing 0.025 --save-iq lock` |
| Wi-Fi, continuous (radio never stops; 2 s rolling buffer decoded by 3 workers) | add `--stream` (`--buffer 2 --workers 3`); every burst's own bearing, time and delay goes to `~/field/df_bursts.csv` |
| Calibrate the cable phase offset on a known source | `sudo python3 df_blade.py --mhz 942.6 --cal 0` then reuse `--cal-phase <rad>` |

### Live field survey (modem → SDR → DF, three terminals)

The modem finds every cell fast, picks the strongest decodable one, and hands it to the SDR; the SDR decodes it
and direction-finds it; a dashboard shows the lot on one screen. Each runs in its own terminal, from `~/fbs-upload`:

| Terminal | Command | Does |
|---|---|---|
| 1 — discover + pick | `sudo python3 modem_scan.py --loop --pick` | scans all bands over and over, writes the strongest cell to `~/field/df_target.json` |
| 2 — decode + DF | `sudo python3 df_blade.py --watch-target ~/field/df_target.json --spacing 0.18 --average 5` | follows that pick, re-targeting automatically when it changes |
| 3 — dashboard | `python3 dashboard.py` | one live screen: target, SDR-decode match, bearing + confidence, clone flag, cells heard |

`--pick 6175:181` forces one cell instead of the strongest; `--lock` holds the first pick for the whole run;
`--relock-margin 6` sets how many dB stronger another cell must be before it switches (default 6); `--pick-floor
-110` ignores cells too weak for the SDR to decode. The dashboard takes `--dir` (default `~/field`),
`--interval` (default 0.5 s) and `--rows`.

### Web control dashboard (`webdash.py`)

One web page, served by the mini PC and opened in a browser on the Mac over the switch (no internet needed). It is
the whole command line with buttons: every tool below can be started and stopped from it, and its full terminal
output is shown live on the page, so you run everything by clicking instead of typing. It launches the same tools
as separate processes (they still write `~/field` and the pcap files), so the command line keeps working unchanged.

```bash
sudo python3 webdash.py            # then open http://<mini-pc-ip>:8000 on the Mac (e.g. http://10.1.0.51:8000)
```

| On the page | Does |
|---|---|
| **Tools** (grouped) | start/stop every tool, with its options as tick-boxes and a target box. Groups: **Scan - keep running** (Modem, LTE, GSM, 5G, Wi-Fi); **Camp on one target** (LTE track, LTE MIB stream, GSM track, Wi-Fi watch); **Modem + SDR together** (Compare, Sync check, Modem timing); **Neighbours & signal** (LTE / GSM neighbours, Spectrum check) |
| Target box | type the EARFCNs / bands / ARFCNs / channels / MACs (as on the command line); blank = that tool's default |
| Option tick-boxes | both antennas (`--dual`), neighbours, no-cancel, save IQ, raster-only, per-band, follow, 5 GHz / BSSID for the Wi-Fi watch, `--secs` |
| **STOP ALL** | stop every running tool at once; each tool button is also a start/stop toggle |
| **Direction finding** | start/stop the DF, set **average** and **bw-rb**; **DF** on a cell points the blade at it (manual), **back to AUTO** follows the modem's pick |
| **Wi-Fi direction finding** | give a MAC + channel + band in the DF card, or click **DF** on a row of the Wi-Fi AP / Wi-Fi watch tables. The bearing uses only that MAC's frames (802.11b beacons + OFDM on 2.4 GHz, OFDM on 5 GHz); its bursts are saved as IQ on lock and go into the recording zip. Set **spacing** to half a wavelength or less (~61 mm at 2.4 GHz, ~29 mm at 5 GHz) |
| **Timings & IQ** | the measured per-reading DF breakdown (capture / acquire / bearing / delay), readings/s, the IQ held per reading and stream rate, LTE decode ms, and the stability line - last value and median, live |
| **Cells (modem + SDR)** | every cell the modem heard, with whether the **SDR has decoded it in this session** (a stale decode from a previous run is not counted), and whether the modem is running |
| **Live output** | the full terminal scrollback of the selected tool - gain lines, cell search, interference cancellation, the result tables, the 5G sweep, the track cycles - following the tail unless you scroll up |
| **pcap files** | click a filename to download it onto the viewing computer (the Mac); the cross deletes it on the mini PC |
| **Mini PC** panel | live CPU, memory, load, CPU + blade temperature, disk free |
| **start recording stats** | append the mini-PC stats to `~/field/dashboard_stats.csv` |

Only one SDR tool can use the BladeRF at a time (start a second and it reports "no bladeRF device available"); the
modem uses its own USB modem, so it can run alongside one SDR tool. Run it with `sudo` (the radio tools need it).
`--port` and `--field` change the port and the folder. It stops any tools it started when you quit it (Ctrl-C).

### Utilities

| I want to… | Command |
|---|---|
| Check signal per band (no decoding) | `python3 spectrum_check.py` |
| Compare antennas one after another (same gains) | `python3 spectrum_check.py --antennas whip panel` |
| Use a LimeSDR instead of the BladeRF | prefix any decoder with `SDR=lime` (see "LimeSDR") |

---

## GSM

### Scan (`gsm_arfcn_fast.py --band …` or several `--arfcn`)
Visits each channel in turn (1-124 first, then 975-1023); a live line shows which ARFCN it is checking. Channels with no GSM signal are left after 1.2 s; a channel with a cell is held
until its Cell ID is decoded (up to 2.5 s). Every channel gets a fresh decoder, which keeps the scan reliable.

Useful options: `--passes 0` (repeat until Ctrl-C), `--verbose` (also list empty channels),
`--csv ~/field/scan.csv` (save the results).

### Track one cell (`gsm_arfcn_fast.py --arfcn N`)
Prints every Cell-ID broadcast (a cell sends it about once a second) and, on exit, a summary: broadcasts
decoded and missed, percentage caught, longest gap and signal level. The summary is also added to
`~/field/track_summary.csv`. Use `--label NAME` to name the run.

### Two antennas (`gsm_dual.py`)
RX1 and RX2 listen to the same channel at different gains (default 20 dB and 40 dB). A strong cell that
overloads the high-gain antenna is still decoded on the low-gain one, and a weak cell is picked up by the
high-gain one. Each decode is tagged **[RX1+RX2]**, **[RX1 only]** or **[RX2 only]**.
`--levels` shows both antennas' signal levels (and warns about clipping).

### Neighbour lists (`gsm_neigh.py`)
Shows the channels each cell tells phones to measure. `--follow` visits every listed channel in turn.
Operators usually list their whole channel block, so most listed channels have no cell.

### Gain
The default gain is **20 dB**. Higher gain (e.g. 40) overloads the radio near strong cells and loses decodes.
If a strong neighbouring channel causes trouble, `--bw 300e3` narrows the radio's filter.

---

## LTE

`lte_decode.py` records each carrier, searches for every cell (PCI) on it, and decodes each one with srsRAN.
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
- **Interference cancellation** (`lte_cancel.py`): every cell whose signals can be rebuilt is removed from the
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

### Tracking one carrier (`lte_track.py`)
Stays on one EARFCN and repeats: record → find every PCI → decode any PCI not identified yet. In a city one
EARFCN carries many cells (different PCIs); this shows them all as they come and go:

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

---

## pcap files

Every tool writes the messages it decodes to `~/field/pcap/<tool>_<date>_<time>.pcapng` (`--pcap FILE` to choose
the name, `--no-pcap` to turn it off). Messages are stored as GSMTAP (UDP port 4729), which Wireshark decodes:

- **GSM:** every message gr-gsm decodes - System Information 1-4, 2bis/2ter/2quater, paging and other BCCH/CCCH
  messages. With two antennas the GSMTAP antenna field says which receiver decoded it (0 = RX1, 1 = RX2).
- **LTE:** the MIB (LTE RRC BCCH-BCH) and SIB1 (BCCH-DL-SCH) of every decoded cell. ARFCN field = EARFCN,
  frame number = the LTE SFN, UDP source port = 10000 + PCI.

**Time:** every packet carries its on-air time (when the cell sent it, not when it was decoded), and the
packets are in time order. Each packet also has a comment spelling it out, for example
`2026-11-27 13:15:51.123456 UTC | LTE EARFCN 6300 | PCI 21 | SIB | SFN 244 | SIB1 | Cell ID 4968724 | TAC 57379 |
Vodafone 234-15`. In Wireshark: the comment is under "Packet comments" (right-click it > Apply as Column to have
it in the list); for clock times in the Time column use View > Time Display Format > UTC Date and Time of Day.

```bash
wireshark ~/field/pcap/lte_20261126_103300.pcapng
tshark -r ~/field/pcap/gsm_scan_20261126_103300.pcapng -V | less
```

The LTE bytes come from the srsRAN patch: after updating the repository, re-run the patch and rebuild srsRAN
once (setup step 3).

---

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

---

## Setup (once)

**On a fresh Ubuntu 24.04 PC:** one script does everything below:

    cd ~/fbs-upload && bash setup_ubuntu.sh

**By hand (e.g. the Pi):**

1. **BladeRF library** (libbladeRF 2.x and `bladeRF-cli`) installed in `/usr/local/lib`.
2. **GNU Radio 3.10, gr-gsm, gr-osmosdr and gr-soapy** with the SoapySDR BladeRF module
   (`SoapySDRUtil --find` should list the BladeRF).
3. **srsRAN 4G** (for LTE), built with the small patch in `osprey 2/srsran_watch` that prints the SIB1 cell
   identity:
   ```bash
   sudo apt install -y build-essential cmake libfftw3-dev libmbedtls-dev libboost-program-options-dev libconfig++-dev libsctp-dev
   cd ~ && git clone --depth 1 https://github.com/srsran/srsRAN_4G.git
   python3 ~/fbs-upload/"osprey 2"/srsran_watch/print_sib1.py
   mkdir -p ~/srsRAN_4G/build && cd ~/srsRAN_4G/build && cmake .. && make -j3 pdsch_ue sib1_regen nr_decode nr_testgen mib_stream
   ```
   The patch makes srsRAN print the decoded cell identity and the raw MIB / SIB bytes (for the pcap files), adds
   SIB1 combining and the PHICH fix, and builds the `sib1_regen` helper used by interference cancellation.
   Re-run these whenever anything in `osprey 2/srsran_watch` changes:
   ```bash
   python3 ~/fbs-upload/"osprey 2"/srsran_watch/print_sib1.py && cd ~/srsRAN_4G/build && cmake .. && make -j3 pdsch_ue sib1_regen nr_decode nr_testgen mib_stream
   ```
4. Optional check that the fast LTE search gives the same answers as the original code:
   `python3 lte_fastsync.py` (ends with `OK`).

---

## Files

| File | Purpose |
|---|---|
| `gsm_arfcn_fast.py` | GSM band / channel scan and single-cell tracking |
| `gsm_dual.py` | GSM with both antennas (tracking and scan) |
| `gsm_neigh.py` | GSM neighbour lists |
| `gsm_freqlist.py` | Decoder for GSM frequency lists (used by `gsm_neigh.py`) |
| `lte_decode.py` | LTE cell identity decoder (and the `--df-target` handover writer) |
| `lte_cancel.py` | LTE interference cancellation and reference-signal (CRS) generation |
| `lte_mib_stream.py` | Every cell's MIB on one carrier, each timestamped to the microsecond |
| `lte_neigh.py` | LTE neighbour-list decoding |
| `nr_decode.py` | 5G NR cell decoder (GSCN/SSB search, MIB, SIB1) |
| `umts_decode.py` | 3G UMTS cell decoder (cell search, PSC, BCH, MIB/SIB1/SIB3) |
| `umts_phy.py` | 3G physical layer: codes, cell search, CPICH despreading, BCH Viterbi/CRC, test signal |
| `umts_rrc.py` | 3G RRC: system-information reassembly and ASN.1 decode (bundled pycrate, LGPL) |
| `wifi_decode.py` | Wi-Fi access-point scanner (beacons across 2.4/5/6 GHz) |
| `wifi_phy.py` | Wi-Fi PHY decoders (802.11b DSSS and 802.11a/g OFDM) and MAC header parsing |
| `wifi_watch.py` | Single-channel Wi-Fi watch: every device from its MAC headers |
| `df_blade.py` | Direction finding: bearing to a cell (PCI-gated) or Wi-Fi device (MAC-gated), and `--watch-target` to follow the modem's pick |
| `df_target.py` | Decoder-to-DF handover file (cell fingerprint read/write) |
| `modem_scan.py` | Reference cell scan with the CALYX modem (AT^NETSCAN); `--pick` hands the strongest cell to the DF blade |
| `dashboard.py` | One live field screen in the terminal: modem discovery + SDR decode + DF bearing (read-only) |
| `webdash.py` | Web control dashboard (served by the mini PC): start/stop the tools, click a cell to direction-find, live system stats |
| `sdr_lime.py` | LimeSDR support for the decoders (`SDR=lime`) |
| `spectrum_check.py` | Antenna check: signal power per frequency, with and without the antennas |
| `lte_track.py` | Tracks every LTE cell on one carrier and saves raw IQ |
| `sigmf_join.py` | Joins the IQ recordings of a tracking run into one file (per sample rate) |
| `iq_export.py` | Exports IQ recordings as decoder-ready files (centred, float32, one file per cell aligned to its subframe 0) with decode commands |
| `lte_fastsync.py` | Faster LTE cell search (identical results) |
| `pcap_out.py` | Writes decoded messages to pcap files (GSMTAP) for Wireshark |
| `common.py` | Shared tables, colours and operator names |
| `osprey 2/` | LTE signal-processing library and the srsRAN patch |
| `NOTES.md` | Technical notes and test findings |

Set `NO_COLOR=1` (or pass `--no-color`) for plain text output.

## Reference scan with the Teltonika CALYX modem (ALA440)

The CALYX's modem decodes cells like a phone does. `modem_scan.py` makes it scan (`AT^NETSCAN`, no SIM needed)
and lists every cell it decoded: EARFCN, PCI, operator, TAC and Cell ID. Each cell is marked with whether the
SDR (`lte_decode.py` / `lte_track.py`, via `~/field/lte_cells.csv`) has decoded it with the same Cell ID.
At the end it prints the `lte_decode.py --cells ...` command for the cells the SDR has not decoded yet.

    sudo modprobe option && echo 1d12 0101 | sudo tee /sys/bus/usb-serial/drivers/option1/new_id   # once per boot
    sudo python3 modem_scan.py                 # LTE, all bands
    sudo python3 modem_scan.py --band 20 3     # only bands 20 and 3 (faster)
    sudo python3 modem_scan.py --rat all       # LTE + GSM
    sudo python3 modem_scan.py --sdr           # then the SDR decodes the same cells, and the two are compared
    sudo python3 modem_scan.py --loop --pick   # loop, and hand the strongest cell to df_blade.py --watch-target

`sudo python3 modem_lock.py --cells 6300:21 76:229` locks the modem to each exact cell (or `--earfcn` to a carrier)
and reads the Cell ID it camps on, to check the SDR's result (the modem is restarted at the end to undo the lock).

`modem_probe.py --cmd 'AT...'` sends any single AT command. Other useful ALA440 commands:
`AT^CELLINFO=1` (serving cell), `AT^CELLINFO=2` (neighbour cells with PCI and RSRP),
`AT^CELLLOCK=1,3,1,<earfcn>,<pci>` (lock onto one cell; set it in flight mode `AT+CFUN=0`, then `AT+CFUN=1`;
`AT^CELLLOCK=0` unlocks, which needs a modem restart to take effect).

### Modem and SDR at the same time: `compare_scan.py`

    sudo python3 compare_scan.py                       # add --dual for both antennas
    python3 lte_decode.py --uk                         # SDR alone: every UK LTE carrier (20 EARFCNs), blind

The modem keeps scanning all LTE bands over and over while the SDR goes once through every carrier
(the UK list plus every EARFCN the modem reports). At the end, one table lists every cell either of them found,
with both Cell IDs: both / modem only / SDR only / different ID. Only this run's results count.
It is saved as ~/field/compare_<time>.csv.

### Repeated passes (`--loop`): known cells get a quick check

Pass 1 decodes every cell fully (MIB, then SIB1 for the Cell ID). From pass 2 a cell already identified only gets
its MIB checked (still there, same PCI, same frequency offset) and is printed as `still on air` with its Cell ID.
SIB1 is decoded again every 10 minutes (`--full-every MINUTES`), and at once if the MIB check fails or the
frequency offset has jumped (a different transmitter on the same PCI). The time goes to the cells not yet decoded.
`--always-decode` keeps the old behaviour (full decode every pass, to measure how reliably each cell decodes).

### Modem and SDR on the same cell at the same time: `sync_check.py`

    sudo python3 sync_check.py --cells 6300:21 6400:1 223:21 9360:236     # or --earfcn ...; add --dual etc.

For each target the modem locks onto it while the SDR decodes it, both shown live: the modem's steps (lock, camp,
Cell ID, TAC, signal RSRP/RSRQ/SINR) and the SDR's normal output (search, decode, reasons for failures). Then a
side-by-side block per target (same / different / only one of them) and a summary table at the end.
`--quiet-sdr` hides the SDR's own lines. Results: ~/field/sync_check.csv.

### Full modem scan of 2G and 4G with timings: `modem_timing.py`

    sudo python3 modem_timing.py               # 2G, 4G band by band, then everything at once; no 3G scan

Each technology is scanned in full (all its bands in one command, which finds the most) and the whole set is
repeated, because each modem scan is a snapshot and weak cells come and go. Every cell found in any round is kept,
with how many rounds saw it and when it was first found; each scan is timed. `--per-band` adds the quick 4G
band-by-band scans. Results: ~/field/modem_timing.csv.

## 3G UMTS: `umts_decode.py`

    python3 umts_decode.py                     # UK 3G bands I (2110-2170 MHz) and VIII (925-960 MHz)
    python3 umts_decode.py --bands I II V VIII # other bands: I II III IV V VIII XIX
    python3 umts_decode.py --uarfcn 10737      # one carrier
    python3 umts_decode.py --selftest          # synthetic 3G cells through the whole decoder (no radio)

It records each band at 30.72 Msps, finds the 5 MHz carriers, then for each one searches the primary sync channel
(P-SCH), finds every cell's scrambling code (PSC 0-511) from the pilot (CPICH), follows its timing and frequency,
and decodes the broadcast channel (BCH: Viterbi + CRC) to read the MIB, SIB1 and SIB3: operator (MCC-MNC), LAC,
RAC and the 28-bit Cell ID (RNC + C-ID). Results: table and `~/field/umts_cells.csv`; the dashboard has a
"UMTS 3G" scan, and 3G cells in the Cells table now have Decode and DF buttons. DF uses only the chosen PSC's
CPICH (`df_blade.py --uarfcn N --psc P`), so another cell on the same carrier does not pull the bearing.
Most UK 3G was switched off by 2025, so expect few or no carriers.

## 5G NR: `nr_decode.py`

    python3 nr_decode.py                      # UK 5G bands n78 (3.3-3.8 GHz), n28 (700 MHz), n3 (1800 MHz)
    python3 nr_decode.py --dual               # both antennas
    python3 nr_decode.py --bands n78 n1 n3    # other bands: n78 n77 n40 n28 n20 n8 n3 n1 n7
    python3 nr_decode.py --freq-mhz 3549.12   # one SSB frequency
    python3 nr_decode.py --selftest           # synthetic 5G cells through the whole decoder (no radio)

It records each band in 18.8 MHz steps (30.72 Msps, 55 ms), searches every sync-raster position (GSCN) for the
5G sync signals, finds every PCI (several per frequency, every beam), decodes the MIB, and for standalone cells
SIB1: NR Cell ID (NCI, 36 bits), TAC and operator. Non-standalone cells (5G added on top of 4G) broadcast no SIB1:
their PCI, beams and signal are shown, but no Cell ID exists over the air for them.

Results: table, `~/field/nr_cells.csv`, and `~/field/pcap/nr_<time>.pcap` (Wireshark decodes the MIB / SIB1 as
NR RRC). The decoding runs in the `nr_decode` helper built with the srsRAN patch (setup step 3 builds it; after
updating the repository run the rebuild command there). How it decodes:

- Python does the radio side (search, timing, frequency offset, 5G symbol timing and the per-symbol phase 5G
  transmitters add, both antennas); srsRAN decodes (PBCH, PDCCH, PDSCH, ASN.1). srsRAN's own 5G receiver assumes
  4G symbol timing, which breaks 30 kHz (3.5 GHz) cells, and lacks the 3.5 GHz CORESET 0 table: both are handled
  here.
- Off-raster cells: non-standalone cells (most UK 3.5 GHz 5G) may put their sync block anywhere on the channel
  raster, not only on the standard search positions (phones are told where by 4G). Every recording with a signal
  in it is also searched at every frequency (neighbouring-subcarrier products correlated against each PSS, then
  refined), about 1.5-5 s per recording; `--raster-only` skips it.
- SIB1 data that fails after its control message decoded is retried on those slots with small frequency
  corrections and with each antenna alone.
- Weak cells: SIB1 control-message candidates are not dropped by srsRAN's pilot gate (the checksum decides),
  and SIB1 repeats are combined. Self-test: MIB down to -10 dB, SIB1 to about -8 dB (synthetic signals).

## Every MIB with its exact time: `lte_mib_stream.py`

    python3 lte_mib_stream.py --earfcn 1363                  # every cell on the carrier, 1 s = 100 MIBs each
    python3 lte_mib_stream.py --earfcn 6225 --loop --dual    # keep going until Ctrl-C

Finds every cell on the EARFCN (lte_decode.py's decoder, Cell ID once from SIB1), lines each cell up on its own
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
Build the helper with the srsRAN patch (setup step 3: `make ... mib_stream`).

## Wi-Fi access points: `wifi_decode.py`

    python3 wifi_decode.py                      # UK 2.4 GHz (ch 1-13) + 5 GHz channels, one sweep
    python3 wifi_decode.py --loop --dual        # keep sweeping, both antennas (Ctrl-C to stop)
    python3 wifi_decode.py --bands 2.4          # one band (2.4, 5, or 6 = the first 6 GHz channels)
    python3 wifi_decode.py --channels 1 6 11    # only these channels
    python3 wifi_decode.py --selftest           # check the decoders on made-up signals (no radio)

Every access point broadcasts a beacon about 10 times a second, unencrypted: network name, MAC address (BSSID),
channel, security (Open / WEP / WPA / WPA2 / WPA3 / Enterprise), country, supported standards (b/g/n/ac/ax)
and often its make and model (WPS). Each channel is recorded for 0.25 s and searched for 802.11b frames
(1-2 Mbps, used by nearly all 2.4 GHz beacons) and 802.11a/g frames (6-54 Mbps, every 5 GHz beacon). Only
beacons and probe responses whose checksum is correct are kept; network traffic is not decoded (encrypted, and
illegal to intercept). The radio is kept open between channels (`--radio cli` to use bladeRF-cli instead).

Output: a NEW line per access point, a table per sweep, ~/field/wifi_aps.csv, and
~/field/pcap/wifi_<time>.pcapng (802.11 + radiotap: Wireshark shows channel, rate, SNR and decodes every beacon;
the packet comment gives the UTC time). The 2750 MHz low-pass filter blocks 5 GHz - use an unfiltered antenna.
The table also gives each access point's channel width (20/40/80/160 MHz) and maker (from its MAC address, with
the IEEE list: `sudo apt install ieee-data`, part of setup_ubuntu.sh; random MACs are marked - extra networks and
phone hotspots), reveals hidden network names when a probe response is heard, and warns when one network name
is used by access points with different security.
Files: `wifi_decode.py` (sweep, tables), `wifi_phy.py` (the 802.11b and 802.11a/g receivers, beacon parsing).

## LTE neighbour lists: `lte_decode.py --neighbours`

    python3 lte_decode.py --uk --dual --neighbours

Each cell also tells phones about the cells around it (system information SIB4: other cells on the same
EARFCN; SIB5: other LTE EARFCNs and their PCIs; SIB6: 3G; SIB7: GSM ARFCNs; SIB24: 5G). With --neighbours every
system information message is read (1.5 s recording per carrier), a "neighbours:" line is shown under each decoded
cell, and at the end a table of every cell's lists plus a check: cells the network lists that were not decoded,
EARFCNs it lists that were not scanned, and decoded cells that no other cell lists. Results:
~/field/lte_neighbours.csv; the SIBs are in the pcap file too. Needs the srsRAN patch re-applied once:
`python3 "osprey 2/srsran_watch/print_sib1.py" && cd ~/srsRAN_4G/build && make -j$(nproc) pdsch_ue`.
GSM neighbour lists: `gsm_neigh.py` (System Information 2/2bis/2ter).

`--save-failed` keeps the recording (0.5 s, both antennas) of a carrier where a cell was found but not decoded,
in ~/field/failed/, with a .json of what was found - send these to work out why a cell fails.

## LimeSDR

Every tool also works with a LimeSDR (USB, Mini or XTRX). Put `SDR=lime` in front of the command:

    sudo apt install soapysdr-tools python3-soapysdr soapysdr-module-lms7 limesuite
    SoapySDRUtil --find="driver=lime"          # check it is seen
    SDR=lime python3 lte_decode.py --uk
    SDR=lime python3 nr_decode.py --uk
    SDR=lime python3 wifi_decode.py
    SDR=lime python3 gsm_arfcn_fast.py --band 900

Connect the antennas to **RX1_L** (used below 2 GHz: 2G, most 4G) and **RX1_H** (used from 2 GHz: 4G band 7/38/40, 5G n78,
Wi-Fi); the right one is picked automatically. Run without `--dual` (that would need RX2).
Without `SDR=lime` the BladeRF is used exactly as before.
Options: `LIME_ANT` (force LNAL, LNAH or LNAW), `LIME_ARGS` (e.g. serial=...), `LIME_GAIN_OFFSET` (dB).
With sudo, keep the setting: `sudo SDR=lime python3 sync_check.py ...`

## Direction finding (DF) - df_blade.py

A separate tool (does not change the decoders). Holds ONE target frequency and compares the signal on the
BladeRF's two coherent channels (RX1, RX2) to give a BEARING to the transmitter, with a confidence. It gives an
angle, not a position: cross bearings from two spots, or move, to pinpoint. Two matched antennas, equal cable
lengths, spacing <= half a wavelength at the target.

    python3 df_blade.py --selftest                                 # check the maths, no radio
    sudo python3 df_blade.py --mhz 2437 --spacing 0.06 --mac AA:BB:CC:DD:EE:FF   # a Wi-Fi AP (ties MAC to bearing)
    sudo python3 df_blade.py --earfcn 1617 --spacing 0.19          # a 4G cell
    sudo python3 df_blade.py --arfcn 13 --spacing 0.16             # a 2G cell
    sudo python3 df_blade.py --nr-arfcn 628032 --spacing 0.04      # a 5G cell
    sudo python3 df_blade.py --mhz 942.6 --cal 0                   # point at a known source to find the cable offset
    sudo python3 df_blade.py --channel 6 --mac AA:BB:CC:DD:EE:FF --spacing 0.06   # MAC-GATED: only this device
    sudo python3 df_blade.py --earfcn 6300 --pci 21 --spacing 0.18         # PCI-GATED: only this cell (flags a clone)

Direction-find whatever the decoders found: a Wi-Fi AP by its MAC (with --mhz), or a cell by its channel number
(--earfcn 4G, --arfcn 2G, --nr-arfcn/--gscn 5G). Every bearing in ~/field/df.csv is tagged with what it points at,
so a MAC or cell ID is tied to its direction. wifi_watch.py prints the ready-made df_blade command, MAC included.

Key options:

- `--spacing M` — the measured distance between the two antennas, in metres. This is the number the bearing maths
  divides by, so it must be the real spacing. It must be <= half a wavelength at the target (the tool warns if
  not): 806 MHz ~18.6 cm, 1800 MHz ~8.1 cm, 2.4 GHz ~6.2 cm, 3.5 GHz ~4.3 cm.
- `--cal DEG` / `--cal-phase RAD` — measure the fixed phase offset from unequal cables against a known source,
  then feed it back so the bearing is referenced correctly.
- `--average N` — for a PCI-gated cell, average the measurement over the last N captures (default 5) for a
  steadier bearing on a stationary target; `--average 1` is the most responsive for a moving platform.
- `--bw-rb RB` — capture at the cell's bandwidth (6/15/25/50/75/100 RB) so the whole channel's reference pilots
  feed the bearing; set automatically from `--target`.

The bearing updates several times a second. For a single (non-cloned) cell it is refined on the cell's reference
pilots (CRS), shown as `[CRS N pilots]`. A reading marked "near endfire" means the target is roughly in line with
the antenna baseline, where a single pair is least accurate and the phase wraps — move the antennas closer or
rotate the pair so the target is off to the side. One baseline cannot tell front from back or mirror left/right;
cross bearings from two spots, or move, to turn a direction into a location.

### Decoder -> DF handover (point at ONE specific cell, even when its EARFCN+PCI is cloned)

An EARFCN and PCI are not unique - a fake base station clones them on purpose - so the decoder hands the DF the
cell's whole fingerprint (PCI, frequency error/CFO, frame timing, bandwidth, Cell ID, operator), and the DF
points at that one physical cell. Anything sharing the PCI but not the rest shows up as a second bearing with a
different frame timing = a possible clone. In the full rig the decoding BladeRF writes the handover and the DF
BladeRFs read it; on one blade, decode then DF.

    sudo python3 lte_decode.py --earfcn 6300 --dual --df-target ~/field/df_target.json   # decode, write handover
    sudo python3 df_blade.py --target ~/field/df_target.json --spacing 0.18              # DF points at that cell

With several cells in the file, df_blade.py lists them and you add `--pci` (and `--earfcn`) to choose. CFO and
timing only carry across separate radios when they share a clock - the same shared clock that makes the two DF
blades one coherent array - so the handover and the coherent DF array are the same hardware requirement.

## Targeted mode - point everything at one target (instead of sweeping)

Once the decoders have found the target, stop sweeping and camp on its one channel, decoding continuously with
timestamps. This is the base for direction finding (df_blade.py needs the target held on one frequency).

    Wi-Fi:  sudo python3 wifi_watch.py --channel 7         # camp on one channel, list every device, find keepalives
    LTE:    sudo python3 lte_track.py --earfcn 1617        # watch every PCI on one carrier, continuously
    2G:     sudo python3 gsm_arfcn_fast.py --arfcn 13       # track one ARFCN continuously
    modem:  sudo python3 sync_check.py --earfcn 1617        # modem + SDR on one carrier

## Wi-Fi watch - one channel, every device - wifi_watch.py

Camps on one Wi-Fi channel (wifi_decode.py sweeps to find networks; this stays put). It reads the MAC header of
every frame - which is never encrypted - so it lists every device on the channel, its maker, whether it is an
access point or a client, and who it talks to. It also flags devices that beat steadily (a camera or doorbell
pinging its access point), which are the ones worth direction-finding, and prints the df_blade.py command for the
strongest one.

    python3 wifi_watch.py --selftest
    sudo python3 wifi_watch.py --channel 7                 # 2.4 GHz channel 7
    sudo python3 wifi_watch.py --channel 36 --band 5
    sudo python3 wifi_watch.py --channel 6 --bssid aa:bb:cc:dd:ee:ff   # only one access point's devices

Devices are logged to ~/field/wifi_watch.csv.

## Dashboard starts at power-on (mini PC)
Once: `cd ~/fbs-upload && sudo sh setup_dashboard_service.sh`. After a `git pull`: `sudo systemctl restart fbs-dashboard`. Log: `journalctl -u fbs-dashboard -f`.

# nr/ - 5G (NR) cell decoding and tracking

| File | What it does |
|---|---|
| `decode.py` | Scan 5G bands: sync blocks, PCI and beams, MIB, and for standalone cells SIB1 (NR Cell ID, TAC, operator) |
| `track.py` | Stay on one or more SSB frequencies and keep checking the cells there (the 5G version of `lte/track.py`) |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

The decoding itself runs in the `nr_decode` helper built from `native/srsran/` (`setup/ubuntu.sh` builds it).

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option, `--selftest` (where offered) to check it on made-up signals with no radio. Ctrl-C stops a tool cleanly and prints its summary.

## Commands

| I want to… | Command |
|---|---|
| Scan the common UK 5G bands (n78, n28, n3) | `python3 nr/decode.py` |
| …with both antennas | `python3 nr/decode.py --dual` |
| Specific bands | `python3 nr/decode.py --bands n78 n1 n3` |
| One SSB frequency | `python3 nr/decode.py --freq-mhz 3549.12` |
| Standard sync-raster positions only (faster) | `python3 nr/decode.py --raster-only` |

### 5G NR: `nr/decode.py`

    python3 nr/decode.py                      # UK 5G bands n78 (3.3-3.8 GHz), n28 (700 MHz), n3 (1800 MHz)
    python3 nr/decode.py --dual               # both antennas
    python3 nr/decode.py --bands n78 n1 n3    # other bands: n78 n77 n40 n28 n20 n8 n3 n1 n7
    python3 nr/decode.py --freq-mhz 3549.12   # one SSB frequency
    python3 nr/decode.py --selftest           # synthetic 5G cells through the whole decoder (no radio)

It records each band in 18.8 MHz steps (30.72 Msps, 55 ms), searches every sync-raster position (GSCN) for the
5G sync signals, finds every PCI (several per frequency, every beam), decodes the MIB, and for standalone cells
SIB1: NR Cell ID (NCI, 36 bits), TAC and operator. Non-standalone cells (5G added on top of 4G) broadcast no SIB1:
their PCI, beams and signal are shown, but no Cell ID exists over the air for them.

Results: table, `~/field/nr_cells.csv`, and `~/field/pcap/nr_<time>.pcap` (Wireshark decodes the MIB / SIB1 as
NR RRC). The decoding runs in the `nr_decode` helper built with the srsRAN patch (`setup/ubuntu.sh` builds it; after
updating the repository run the rebuild command in `native/README.md`). How it decodes:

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

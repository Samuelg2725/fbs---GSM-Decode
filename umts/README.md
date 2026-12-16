# umts/ - 3G (UMTS) cell decoding

| File | What it does |
|---|---|
| `decode.py` | Scan 3G bands: carriers, scrambling codes (PSC), BCH -> operator, LAC, RAC, Cell ID |
| `phy.py` | The 3G physical layer: codes, cell search, CPICH, BCH decoding, and a synthetic test signal |
| `rrc.py` | 3G system information (ASN.1, using the bundled pycrate in `third_party/`) |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option, `--selftest` (where offered) to check it on made-up signals with no radio. Ctrl-C stops a tool cleanly and prints its summary.

## Commands

| I want to… | Command |
|---|---|
| Scan the UK 3G bands (I 2100 MHz, VIII 900 MHz) | `python3 umts/decode.py` |
| Keep scanning | `python3 umts/decode.py --loop` |
| Specific UARFCNs | `python3 umts/decode.py --uarfcn 10737 2950` |
| DF one 3G cell (UARFCN + PSC) | `python3 df/blade.py --uarfcn 10737 --psc 123 --spacing 0.1` |

### 3G UMTS: `umts/decode.py`

    python3 umts/decode.py                     # UK 3G bands I (2110-2170 MHz) and VIII (925-960 MHz)
    python3 umts/decode.py --bands I II V VIII # other bands: I II III IV V VIII XIX
    python3 umts/decode.py --uarfcn 10737      # one carrier
    python3 umts/decode.py --selftest          # synthetic 3G cells through the whole decoder (no radio)

It records each band at 30.72 Msps, finds the 5 MHz carriers, then for each one searches the primary sync channel
(P-SCH), finds every cell's scrambling code (PSC 0-511) from the pilot (CPICH), follows its timing and frequency,
and decodes the broadcast channel (BCH: Viterbi + CRC) to read the MIB, SIB1 and SIB3: operator (MCC-MNC), LAC,
RAC and the 28-bit Cell ID (RNC + C-ID). Results: table and `~/field/umts_cells.csv`; the dashboard has a
"UMTS 3G" scan, and 3G cells in the Cells table now have Decode and DF buttons. DF uses only the chosen PSC's
CPICH (`df/blade.py --uarfcn N --psc P`), so another cell on the same carrier does not pull the bearing.
Most UK 3G was switched off by 2025, so expect few or no carriers.

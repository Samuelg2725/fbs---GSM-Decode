# Libraries and their APIs

The code is a set of libraries (one folder each) plus the programs that use them (the dashboard, the Pi agent,
the tools). Each library has an **`api.py`**: a short list of plain calls that hides which file inside the
folder does the work. Use the `api.py` from another program or project. The files behind it can then change
without breaking you.

```python
import lte.api as LTE
hits = LTE.find_pci(LTE.resample(samples, rate))
```

Every `api.py` starts with a usage example. `python3 tests/apis.py` runs each one on made-up signals.

## Layers

Each library depends only on libraries in a **lower** layer, never sideways or upwards. That means you can
lift a library out together with the layers below it, and nothing else.

| Layer | Library | What it does | Needs |
|---|---|---|---|
| 0 | `core/` | Channel numbers to frequencies and bands, the "DF this cell" target file, pcapng writer, learned gain, console output, `~/field` | Python 3.10+ |
| 1 | `sdr/` | BladeRF and LimeSDR: list, open, capture, nonstop streaming, int16 → complex samples | numpy; libbladeRF, or SoapySDR + LimeSuite for a Lime |
| 1 | `gps/` | u-blox ZED-F9R reader (UBX / NMEA), heading, true bearings, locating a transmitter from bearings | numpy |
| 1 | `modems/` | Calyx (`AT^NETSCAN`) and Quectel (`AT+QSCAN`) cell scans | Python 3 |
| 2 | `lte/` | 4G: PCI search, MIB, SIB1, Cell ID / TAC, neighbours; also the shared srsRAN and recording helpers | numpy, scipy; srsRAN 4G for the full scanner |
| 2 | `gsm/` | 2G: system information neighbour lists; scanning and decoding with gr-gsm | Python 3; GNU Radio + gr-gsm to decode |
| 3 | `nr/` | 5G: sync raster, bands, SSB search, MIB, SIB1 | numpy; srsRAN-based `nr_decode` helper |
| 3 | `umts/` | 3G: cell search (PSC), BCH, PLMN / LAC / Cell ID | numpy; pycrate (bundled in `third_party/`) |
| 3 | `wifi/` | 802.11b and 802.11a/g beacons: decode, parse, test transmitter | numpy |
| 4 | `df/` | Direction finding: 2-antenna bearings, 4-antenna array (calibration, MUSIC / Capon), per-cell gating | numpy, scipy |
| 5 | `dashboard/`, `pi/`, `tools/`, `tests/` | Programs: use the libraries, nothing imports them | |

`python3 tools/check_layers.py` checks this rule on every import (it is part of `python3 -m tests`). The one
allowed exception is the program `nr/track.py`, which uses `df/` to give live 5G bearings.

## The APIs at a glance

| Import | Main calls |
|---|---|
| `core.api as CORE` | `resolve`, `lte_downlink_mhz`, `umts_band`, `nr_band`, `read_df_target`, `write_df_targets`, `PcapWriter`, `suggest_gain`, `field_dir` |
| `sdr.api as SDR` | `devices`, `open`, `capture`, `to_iq`, `stream`, `close`, `radio_name` |
| `gps.api as GPS` | `Parser`, `find_port`, `state`, `heading`, `true_bearings`, `locate`, `bearing_to`, `distance` |
| `modems.api as M` | `open_port`, `calyx_netscan`, `calyx_parse`, `quectel_parse` |
| `lte.api as LTE` | `earfcn_to_mhz`, `resample`, `find_pci`, `decode_mib`, `decode_sib1`, `neighbours_from_text`, `test_cell` |
| `gsm.api as GSM` | `neighbours`, `frequency_list`, `decode_samples` |
| `nr.api as NR` | `gscn_to_mhz`, `nr_arfcn`, `band_of`, `BANDS` |
| `umts.api as UMTS` | `uarfcn_mhz`, `band_of`, `options`, `detect_cells`, `identify`, `test_cell` |
| `wifi.api as WIFI` | `channel_mhz`, `decode_dsss`, `decode_ofdm`, `parse_beacon`, `test_beacon` |
| `df.api as DF` | `frequency`, `pair_bearing`, `calibrate`, `check`, `make_cal`, `array_bearings`, `open_array` |

Samples are numpy `complex64` with full scale 1.0 unless a call says otherwise. Frequencies are in Hz in
`sdr` and `df`, and in MHz in the channel-number helpers (as the 3GPP tables give them).

## Taking a library into another project

1. Copy the library folder **and every folder in a lower layer that it imports** (at least `core/`).
   `tools/check_layers.py` lists who imports what if you are unsure.
2. Keep the folder names: imports are absolute (`import core.common`), so the folders must sit side by side
   at the top of your project or on `PYTHONPATH`.
3. Install what the table above lists for those libraries (`setup/ubuntu.sh` shows the exact packages).
4. Call only the `api.py`. If you need something it does not offer, add it there rather than importing an
   inner file, so the next project can use it too.
5. Run the library's self-test (`python3 -m tests` lists them) to check it works in its new home.

Examples:

* **Locate a transmitter from bearings** (no radio): `gps/` + `core/`.
* **4G cell identity from recorded samples**: `lte/` + `sdr/` + `core/` (`sdr` only for `to_iq`).
* **Two-antenna bearing on any signal**: `df/` + `lte/` + `sdr/` + `core/`.
* **Wi-Fi beacon decoding**: `wifi/` + `sdr/` + `core/`.

## Tests

```bash
python3 -m tests
```

runs every library's self-test and the layer check (`python3 -m tests quick` skips the slow ones,
`python3 -m tests gps lime` runs just those). `python3 -m df.tests` still runs the direction-finding suite
on its own.

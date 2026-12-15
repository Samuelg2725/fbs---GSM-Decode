# sdr/ - radio helpers shared by the tools

| File | What it does |
|---|---|
| `iq_stream.py` | Nonstop two-antenna IQ stream into a rolling buffer (continuous DF without gaps) |
| `lime.py` | LimeSDR support: put `SDR=lime` in front of a decoder command |
| `sigmf_join.py` | Join a tracking run's IQ recordings into one SigMF file per sample rate |
| `hackrf_capture.py` | Record one capture from a HackRF One |

The BladeRF itself is opened by `lte/decode.py` (its `LibRadio`), which the other decoders use too.

### LimeSDR

Every tool also works with a LimeSDR (USB, Mini or XTRX). Put `SDR=lime` in front of the command:

    sudo apt install soapysdr-tools python3-soapysdr soapysdr-module-lms7 limesuite
    SoapySDRUtil --find="driver=lime"          # check it is seen
    SDR=lime python3 lte/decode.py --uk
    SDR=lime python3 nr/decode.py --uk
    SDR=lime python3 wifi/decode.py
    SDR=lime python3 gsm/scan.py --band 900

Connect the antennas to **RX1_L** (used below 2 GHz: 2G, most 4G) and **RX1_H** (used from 2 GHz: 4G band 7/38/40, 5G n78,
Wi-Fi); the right one is picked automatically. Run without `--dual` (that would need RX2).
Without `SDR=lime` the BladeRF is used exactly as before.
Options: `LIME_ANT` (force LNAL, LNAH or LNAW), `LIME_ARGS` (e.g. serial=...), `LIME_GAIN_OFFSET` (dB).
With sudo, keep the setting: `sudo SDR=lime python3 tools/sync_check.py ...`

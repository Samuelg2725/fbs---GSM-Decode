# sdr/ - radio helpers shared by the tools

| File | What it does |
|---|---|
| `radio.py` | Opens the BladeRF (or a LimeSDR with `SDR=lime`) and captures: used by every decoder and the DF |
| `iq_stream.py` | Nonstop two-antenna IQ stream into a rolling buffer (continuous DF without gaps) |
| `lime.py` | LimeSDR support (decoders, scans, DF, nonstop stream); the dashboard uses it when a Lime has a job |
| `sigmf_join.py` | Join a tracking run's IQ recordings into one SigMF file per sample rate |
| `hackrf_capture.py` | Record one capture from a HackRF One |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

```python
import sdr.api as SDR
raw = SDR.capture(806e6, 7.68e6, 0.05, gain=30, dual=True)   # int16 rows I1, Q1, I2, Q2
x1, x2 = SDR.to_iq(raw, 0), SDR.to_iq(raw, 2)
```

### LimeSDR

Every decoder and scan, the one-blade-style direction finding (two antennas) and the nonstop stream also work with
a LimeSDR. Not with a Lime: the 3-blade array and the coherence test (they need BladeRF clock and TX features).

**From the dashboard (normal way):** plug the Lime into a USB 3 port. It appears in **Settings → LimeSDRs** and
on **Rig check**. Give it a job:
- **decode + scans**: the decode service and every scan run on the Lime, DF stays on the blade - both at once.
- **DF**: direction finding runs on the Lime (LimeSDR USB only - it has two receive channels).
- With **no BladeRF plugged in**, everything uses the Lime without setting anything.

The dashboard then starts those tools with `SDR=lime LIME_ARGS=serial=...` by itself.

**Install once (mini PC):**

    sudo apt install soapysdr-tools python3-soapysdr soapysdr-module-lms7 limesuite
    python3 sdr/lime.py --check          # sees it, opens it, receives 50 ms

**Antennas:** below 2 GHz (2G, most 4G) on **RX1_L** (and **RX2_L** for the second antenna / DF), from 2 GHz
(4G band 7/38/40, 5G n78, Wi-Fi) on **RX1_H** / **RX2_H**; the right input is picked by frequency. The two
channels share one receive synthesiser, so their phase is locked; "Zero on target" on the DF page takes out the
fixed offset between them, as with the blade.

| Model | Receive channels | What it can do |
|---|---|---|
| LimeSDR USB | 2 | decode, scans, `--dual`, direction finding |
| LimeSDR Mini (v1 / 2.0) | 1 | decode and scans only |

**By hand:** put `SDR=lime` in front of a command (`SDR=lime python3 lte/decode.py --uk`,
`SDR=lime python3 df/blade.py --mhz 942.6 --spacing 0.15`); with sudo: `sudo SDR=lime python3 ...`.
Options: `LIME_ANT` (force LNAL, LNAH or LNAW), `LIME_ARGS` (e.g. `serial=...`), `LIME_GAIN_OFFSET` (dB: the Lime's
gain scale is not the blade's; adjust this if levels show clipping or are very low).

**Test without a Lime:** `python3 -m tests lime` (a fake SoapySDR in `sdr/fake_soapy/` acts as a LimeSDR USB and
a Mini; includes a whole DF run).

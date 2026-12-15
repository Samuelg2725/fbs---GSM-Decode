# native/ - C / C++ helpers for srsRAN

`srsran/` holds our additions to srsRAN 4G. They are copied into a srsRAN source tree and built there
(`setup/ubuntu.sh` does it all):

| File | What it adds |
|---|---|
| `print_sib1.py` | Patches srsRAN's `pdsch_ue` to print the decoded cell identity and the raw MIB / SIB bytes (for the pcap files) |
| `sib1_print.cc` | The printing code it adds |
| `sib1_regen.c` | Rebuilds a decoded cell's SIB1 subframe (used by LTE interference cancellation) |
| `mib_stream.c` | Demodulates every MIB on its own (used by `lte/mib_stream.py`) |
| `nr_decode.cc` | The 5G MIB / SIB1 decoder used by `nr/decode.py` |
| `nr_testgen.cc` | Synthetic 5G cells for the 5G self-test |

1. **BladeRF library** (libbladeRF 2.x and `bladeRF-cli`) installed in `/usr/local/lib`.
2. **GNU Radio 3.10, gr-gsm, gr-osmosdr and gr-soapy** with the SoapySDR BladeRF module
   (`SoapySDRUtil --find` should list the BladeRF).
3. **srsRAN 4G** (for LTE), built with the small patch in `native/srsran` that prints the SIB1 cell
   identity:
   ```bash
   sudo apt install -y build-essential cmake libfftw3-dev libmbedtls-dev libboost-program-options-dev libconfig++-dev libsctp-dev
   cd ~ && git clone --depth 1 https://github.com/srsran/srsRAN_4G.git
   python3 ~/fbs-upload/native/srsran/print_sib1.py
   mkdir -p ~/srsRAN_4G/build && cd ~/srsRAN_4G/build && cmake .. && make -j3 pdsch_ue sib1_regen nr_decode nr_testgen mib_stream
   ```
   The patch makes srsRAN print the decoded cell identity and the raw MIB / SIB bytes (for the pcap files), adds
   SIB1 combining and the PHICH fix, and builds the `sib1_regen` helper used by interference cancellation.
   Re-run these whenever anything in `native/srsran` changes:
   ```bash
   python3 ~/fbs-upload/native/srsran/print_sib1.py && cd ~/srsRAN_4G/build && cmake .. && make -j3 pdsch_ue sib1_regen nr_decode nr_testgen mib_stream
   ```
4. Optional check that the fast LTE search gives the same answers as the original code:
   `python3 lte/fastsync.py` (ends with `OK`).

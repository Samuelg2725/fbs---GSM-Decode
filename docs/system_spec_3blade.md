# FBS detection + direction-finding rig — system spec

Draft for review. Target build: **3× BladeRF 2.0 micro** (2 for direction finding, 1 for decoding) plus
cellular modems, on one host computer. Written to brief the hardware order; figures are requirements to shop
against, not fixed part numbers. Items marked **CONFIRM** need checking against current stock/firmware before
ordering.

---

## 1. What the rig has to do

| Blade | Role | Antennas | Runs |
|-------|------|----------|------|
| #1 + #2 | **Direction finding** — one coherent array | 4 total (2 per blade) | phase/bearing processing (`df_blade.py`) |
| #3 | **Decoding** — 2G/4G/5G cell identity | 1–2 | `lte_decode.py`, `nr_decode.py`, `gsm_arfcn_fast.py` |
| modems | reference / cross-check | their own | modem tools |

Workflow: the decode blade identifies the target cell and hands its full fingerprint (PCI, CFO, bandwidth,
Cell ID) to the DF blades, which point the 4-antenna array at that one cell. Crossed bearings → a location.

## 2. The one requirement that makes or breaks it: a coherent DF array

Two antennas on **one** blade are phase-coherent for free (they share the chip's internal oscillator — that is
why a single blade can already direction-find). Two **separate** blades are **not** coherent unless they are
wired to:

1. **A shared reference clock** — one blade's clock output drives the other, or (better) one external reference
   feeds both. **CONFIRM** the exact clock-in/out method and connectors for the BladeRF 2.0 micro with Nuand,
   and that the firmware supports it.
2. **Sample-level trigger sync** — so all four channels start sampling on the same sample, using the blades'
   trigger/sync signal (Nuand's MIMO/synchronisation guidance). **CONFIRM** cabling.

Without both, the 4 antennas are not an array and the two DF blades can only each give their own mirror-
ambiguous bearing. **This is the #1 integration risk — validate it on the bench before anything else.**

Good news: this same shared clock is what lets CFO and frame timing in the decode→DF handover carry **across**
boxes (on one blade they carry for free). So the coherent array and the handover are the *same* wire, not two
jobs.

### Strongly recommended: a GPSDO (GPS-disciplined oscillator)

A GPSDO feeds all three blades one disciplined reference **and** gives absolute time + position. It solves three
things at once: (a) the shared clock above; (b) turning bearings into a **location** (you need to know where the
array is and which way it points); (c) a rock-steady frequency reference so a real (GPS-locked) tower's tiny CFO
can be told from a fake SDR's drift — a core "is this an FBS?" tell. **CONFIRM** a GPSDO whose output matches
the blades' reference input.

## 3. Antennas and cabling

- **Four matched antennas** for the DF array; identical model, identical **cable length** to each (any cable-
  length difference is a fixed phase offset — measure once with `df_blade.py --cal`, feed back `--cal-phase`).
- **Spacing ≤ half a wavelength** at the target band, or bearings are ambiguous. One spacing cannot serve all
  bands — plan adjustable mounts or per-band arrays:

| Band | Freq | Half-wavelength (max spacing) |
|------|------|------|
| 800 MHz (B20) | 806 MHz | ~18.6 cm |
| 900 MHz (GSM) | ~940 MHz | ~16 cm |
| 1800 MHz (B3) | 1842 MHz | ~8.1 cm |
| 2.4 GHz Wi-Fi | 2437 MHz | ~6.2 cm |
| 2600 MHz (B7) | 2655 MHz | ~5.6 cm |
| 3500 MHz (5G) | 3500 MHz | ~4.3 cm |

## 4. Host computer

The host runs GNU Radio + srsRAN (CPU-heavy) **and** streams several SDRs + modems at once. Key points, in
order of how often they get missed:

- **Multiple independent USB3 controllers.** Each BladeRF wants a full USB3 (5 Gbps) lane; three blades sharing
  one controller/hub will starve and drop samples, especially at 15–30 Msps. Spec a machine with **several USB3
  host controllers** (not just several ports off one), or add PCIe USB3 host cards. **This rules out most mini
  PCs** — they typically expose many ports off one controller. A small mini-ITX desktop or a workstation-class
  SFF with free PCIe slots is the safer base. **CONFIRM** controller count on any candidate.
- **CPU:** modern 8-core minimum (recent i7/i9 or Ryzen 7/9 class); more cores help the parallel FFT/decoding.
- **RAM:** 32 GB. srsRAN + GNU Radio + wide IQ buffers; the decoder already chunks captures to dodge a GNU Radio
  memory leak, and wide DF captures are large.
- **Storage:** fast NVMe SSD. Recording IQ at 15.36 Msps is ~123 MB/s *per channel* in cf32; several channels at
  once is a GB/s burst. NVMe (or enough RAM to stay in memory) avoids dropped samples.
- **OS:** Ubuntu (matches the current mini-PC setup; `setup_ubuntu.sh` installs the stack).
- **Power/thermal:** three SDRs + modems + sustained CPU load run hot and draw real power — size cooling and PSU
  (and any vehicle/drone power) for continuous load, not idle.

## 5. Modems

The cellular modems (e.g. Quectel-class) each take a USB lane and SIM. Count them in the USB-bandwidth budget
above. **CONFIRM** exact modem models/bands wanted with Chris.

## 6. Open questions for Chris before ordering

1. Fixed, vehicle, or drone mount? (Drives size/power/weight and whether we need adjustable per-band arrays.)
2. Which bands are in scope first? (Sets the antenna spacing design.)
3. How many modems, which bands?
4. Budget ceiling for the host + GPSDO?

## 7. Build/validate order (lowest risk)

1. Host with the USB3 controller headroom — prove 3 blades + modems stream at full rate without drops.
2. Shared clock + trigger between the two DF blades — prove 4-channel phase coherence on a known source.
3. GPSDO in as the common reference + position/time.
4. Antenna array at the first target band's spacing, matched cables, calibrate (`--cal`).
5. End-to-end: decode blade → handover → DF array points at the cell → crossed bearings → location.

The software for steps 4–5 (handover, PCI/CRS-gated bearing, clone flagging) already exists and is tested on one
blade; the array and clock are what the hardware order has to deliver.

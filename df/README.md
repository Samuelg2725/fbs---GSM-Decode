# df/ - direction finding

Gives a bearing to ONE chosen transmitter: a cell (gated by its PCI / BSIC / PSC, so other cells on the same channel
do not pull the bearing) or a Wi-Fi device (gated by its MAC). A second bearing for the same identity from another
direction is the clone / fake base station warning.

Two set-ups:

- **One blade, two antennas** (works now): `df/blade.py`. Blade RX1 + RX2 share one tuner, so the phase between
  them gives the angle. One pair of antennas cannot tell front from back.
- **Three blades, four antennas** (written, waiting for the two new blades): `df/array/`. Blade A decodes and sends
  the calibration signal; blades B and C receive on four antennas on a shared clock; MUSIC gives a full 360 degree
  bearing. The dashboard's **Array** page drives it; with fewer than 3 blades plugged in it stays off and nothing
  else changes.

## Commands

| I want to… | Command |
|---|---|
| Check the maths, no radio | `python3 df/blade.py --selftest` and `python3 -m df.tests` (all self-tests) |
| Point at a 4G cell by channel | `sudo python3 df/blade.py --earfcn 1617 --spacing 0.19` |
| Point at a 2G / 5G cell | `sudo python3 df/blade.py --arfcn 13 --spacing 0.16` / `--nr-arfcn 628032 --spacing 0.04` |
| PCI-gated: only one 4G cell (flags a clone) | `sudo python3 df/blade.py --earfcn 6300 --pci 21 --spacing 0.18` |
| Follow a cell the decoder handed over | `sudo python3 df/blade.py --target ~/field/df_target.json --pci 21 --earfcn 6300 --spacing 0.18` |
| Follow whichever cell the modem picks (auto) | `sudo python3 df/blade.py --watch-target ~/field/df_target.json --spacing 0.18` |
| Capture at the cell's bandwidth (more pilots) | add `--bw-rb 50` (set automatically by `--target`) |
| Average over N captures / no averaging (moving) | add `--average 8` / `--average 1` |
| Print per-reading timing (capture + acquire + bearing) | add `--timing` |
| Stress/stability stats (readings, re-acquires, jitter) | printed every minute and on exit (no flag) |
| Point at a Wi-Fi AP by frequency + MAC | `sudo python3 df/blade.py --mhz 2437 --mac AA:BB:CC:DD:EE:FF --spacing 0.06` |
| MAC-gated: only one Wi-Fi device on a channel | `sudo python3 df/blade.py --channel 6 --mac AA:BB:CC:DD:EE:FF --spacing 0.06` |
| …5 GHz, saving the target's frames as IQ on lock | `sudo python3 df/blade.py --channel 36 --band 5 --mac AA:BB:CC:DD:EE:FF --spacing 0.025 --save-iq lock` |
| Wi-Fi, continuous (radio never stops; 2 s rolling buffer decoded by 3 workers) | add `--stream` (`--buffer 2 --workers 3`); every burst's own bearing, time and delay goes to `~/field/df_bursts.csv` |
| Calibrate the cable phase offset on a known source | `sudo python3 df/blade.py --mhz 942.6 --cal 0` then reuse `--cal-phase <rad>` |
| One blade: phase-coherence bench test (TX1 -> splitter -> RX1 + RX2, 50 Ω caps on spare outputs, no antennas) | `sudo python3 df/coherence.py --mhz 1842.5` (`--sim` / `--selftest` without hardware) |
| One blade: log how the phase drifts as it warms up | `sudo python3 df/coherence.py --mhz 1842.5 --watch 30` -> `~/field/coherence_watch.csv` |
| Compass bearings and "where is it?" (needs the ZED-F9R GPS) | see [gps/README.md](../gps/README.md) |
| Array: check it without hardware | `python3 df/array/check.py --sim` and `python3 df/array/bearings.py --sim` |
| Array: name the blades (first time) | `python3 df/array/check.py --a SERIAL_A --b SERIAL_B --c SERIAL_C --save` |
| Array: check clocks, cables, channels | `python3 df/array/check.py --mhz 1842.5` |
| Array: measure the splitter's ports (once per band) | `python3 df/array/check.py --mhz 1842.5 --splitter` |
| Array: bearings to one 4G cell | `python3 df/array/bearings.py --earfcn 1300 --pci 21 --spacing 0.05` |

Run from the repository folder (`cd ~/fbs-upload`, and `export LD_LIBRARY_PATH=/usr/local/lib` for the blade). Add `--help` to any command for every option. Ctrl-C stops a tool cleanly and prints its summary.

## The library (for other code)

Every job is in its own file; the commands above are thin front doors. Other programs should use `df/api.py`:

```python
import df.api as DF
f = DF.frequency("lte", 1300)                            # channel number -> Hz
bearing, confidence, phase = DF.pair_bearing(x1, x2, 0.08, f)   # two antennas
meas = DF.calibrate(X, rate); ok, rows = DF.check(meas)  # four antennas: calibrate and check
cal = DF.make_cal(meas, rate, f, 30)
for b in DF.array_bearings(X, cal, "lte", 21, f, spacing=0.05):
    print(b["label"], b["bearing"], b["confidence"])     # one line per copy of the cell (sync#2 = possible clone)
```

| File / folder | What it holds |
|---|---|
| `api.py` | The simple API above |
| `blade.py` | The 2-antenna DF command (and every name older code used as `import df.blade as D`) |
| `coherence.py` | One-blade phase-coherence bench test (TX1 → splitter → RX1 + RX2), `--watch` for warm-up drift |
| `consts.py`, `channels.py`, `dsp.py`, `bearing.py`, `cal.py`, `output.py` | Shared numbers, channel -> MHz, small signal helpers, 2-antenna bearing, 2-antenna zero offset, CSV / printed output |
| `gate/` | Find ONE target in a capture: `lte.py`, `nr.py`, `gsm.py`, `umts.py`, `wifi.py` |
| `run/` | The 2-antenna DF loops per technology, and `watch.py` (follow the dashboard's target) |
| `array/` | 4 antennas: `geometry.py`, `doa.py` (MUSIC / Capon / Bartlett), `cal.py` (calibration, checks, splitter), `gating.py`, `config.py`, `control.py` (cable steps), `workflow.py`, and the commands `check.py`, `bearings.py` |
| `radio/` | The hardware: `bladerf.py` (libbladeRF), `stream.py` (nonstop RX, looping TX), `array.py` (blades B + C on a shared clock), `sim.py` (no-hardware stand-ins) |
| `tests/` | Self-tests: `python3 -m df.tests` (all DF) or `python3 -m df.tests array` (one); `python3 -m tests` runs every library's |

A separate tool (does not change the decoders). Holds ONE target frequency and compares the signal on the
BladeRF's two coherent channels (RX1, RX2) to give a BEARING to the transmitter, with a confidence. It gives an
angle, not a position: cross bearings from two spots, or move, to pinpoint. Two matched antennas, equal cable
lengths, spacing <= half a wavelength at the target.

    python3 df/blade.py --selftest                                 # check the maths, no radio
    sudo python3 df/blade.py --mhz 2437 --spacing 0.06 --mac AA:BB:CC:DD:EE:FF   # a Wi-Fi AP (ties MAC to bearing)
    sudo python3 df/blade.py --earfcn 1617 --spacing 0.19          # a 4G cell
    sudo python3 df/blade.py --arfcn 13 --spacing 0.16             # a 2G cell
    sudo python3 df/blade.py --nr-arfcn 628032 --spacing 0.04      # a 5G cell
    sudo python3 df/blade.py --mhz 942.6 --cal 0                   # point at a known source to find the cable offset
    sudo python3 df/blade.py --channel 6 --mac AA:BB:CC:DD:EE:FF --spacing 0.06   # MAC-GATED: only this device
    sudo python3 df/blade.py --earfcn 6300 --pci 21 --spacing 0.18         # PCI-GATED: only this cell (flags a clone)

Direction-find whatever the decoders found: a Wi-Fi AP by its MAC (with --mhz), or a cell by its channel number
(--earfcn 4G, --arfcn 2G, --nr-arfcn/--gscn 5G). Every bearing in ~/field/df.csv is tagged with what it points at,
so a MAC or cell ID is tied to its direction. wifi/watch.py prints the ready-made df/blade.py command, MAC included.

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

#### Decoder -> DF handover (point at ONE specific cell, even when its EARFCN+PCI is cloned)

The file format and its reader / writer are in `core/df_target.py` (both the decoders and the DF use it).

An EARFCN and PCI are not unique - a fake base station clones them on purpose - so the decoder hands the DF the
cell's whole fingerprint (PCI, frequency error/CFO, frame timing, bandwidth, Cell ID, operator), and the DF
points at that one physical cell. Anything sharing the PCI but not the rest shows up as a second bearing with a
different frame timing = a possible clone. In the full rig the decoding BladeRF writes the handover and the DF
BladeRFs read it; on one blade, decode then DF.

    sudo python3 lte/decode.py --earfcn 6300 --dual --df-target ~/field/df_target.json   # decode, write handover
    sudo python3 df/blade.py --target ~/field/df_target.json --spacing 0.18              # DF points at that cell

With several cells in the file, df/blade.py lists them and you add `--pci` (and `--earfcn`) to choose. CFO and
timing only carry across separate radios when they share a clock - the same shared clock that makes the two DF
blades one coherent array - so the handover and the coherent DF array are the same hardware requirement.

## The array in more detail

Antenna layout (`--geometry square`, the default; `--spacing` = side of the square in metres):

```
      FRONT (0 deg)
   B-RX1 ----- B-RX2
     |           |
   C-RX2 ----- C-RX1
```

Bearing 0 = the front edge's direction, 90 = right, 180 = behind, 270 = left. Spacing under half a wavelength
(1800 MHz -> 8.3 cm, 3500 MHz -> 4.3 cm). Clock chain: A CLKOUT -> B CLKIN, B CLKOUT -> C CLKIN.

Calibration: the four array cables go on the splitter's outputs (channel k on port k), blade A TX1 into its input at
the lowest level - nothing goes on air. The check passes when: clock drift < 0.05 Hz, phase jitter < 2 deg,
coherence > 0.9, signal/noise > 15 dB, level spread < 6 dB, no clipping, and repeats hold within 2 deg and 1 ns.
Then the same cables go back on the same antennas. Changing frequency or gain, or restarting, means calibrating
again. The hardware plan is in `docs/system_spec_3blade.md`.

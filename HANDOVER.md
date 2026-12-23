# FBS rig - handover notes (December 2026)

Everything needed to carry on with this project. Read this first, then `README.md` (the folder map;
each folder has its own README with its commands) and `docs/NOTES.md` (test findings). The 3-blade plan is in `docs/system_spec_3blade.md`.

---

## 1. What the rig is

A **fake base station (FBS) detection and direction-finding rig**. It lists every 2G / 3G / 4G / 5G cell and
Wi-Fi device around it, decodes each cell's identity itself with an SDR, compares that with what real modems
report, and points a two-antenna direction finder at any one cell to get a bearing.

It runs **offline in the field**: no internet, no CDN. Everything (web page, libraries) is local.

### Hardware

| Part | What it is | Where |
|---|---|---|
| Mini PC `revector-pc` | Ryzen 5 7430U, Ubuntu 26.04, Python 3.14, user `revector` | runs the dashboard and all SDR work |
| BladeRF 2.0 micro x1 (in use) | SDR, 2 RX channels on one tuner (phase-coherent) | mini PC USB |
| BladeRF 2.0 micro x2 (**just arrived, not set up yet**) | for the 3-blade plan (see section 9) | - |
| Raspberry Pi 5 `fbs-pi` | "modem box", user `revector`, runs `pi/agent.py` as service `fbs-pi-agent` | network-linked to the mini PC |
| 2x Calyx / Teltonika ALA440 | 2G/3G/4G modems, `AT^NETSCAN` cell scans, no SIM needed. USB ID 1d12:0101 (shows as 2ecc:3001 "WUKONG" while booting). **Both report the same serial**, so they are told apart by USB socket path (e.g. 3-1, 3-2) | Pi USB |
| Quectel RG255C | 5G (and 4G) modem, USB ID 2c7c:0316 | Pi USB |

Pi USB power: the Calyx modems failed to enumerate (dmesg `-71`) until `usb_max_current_enable=1` was added
to `/boot/firmware/config.txt` on the official 27 W supply. If modems keep dropping, suspect power first
(a powered USB hub is the next fix).

### Access

- Dashboard: `http://10.1.0.51:8000` from the Mac (the mini PC). The old page is at `/classic`.
- Repo on the mini PC: `~/fbs-upload`. Results and logs: `~/field` (the real user's home, even under sudo).
- GitHub: `samuelg2725/fbs---gsm-decode`. The mini PC's checkout already tracks the work branch, so `git pull` is enough.
- **Passwords never go in code, docs, logs or commits.** The update scripts ask for them when needed.

---

## 2. How to update and run

On the mini PC, after code is pushed:

```bash
cd ~/fbs-upload && git pull
```

The Pi has no git. The mini PC copies the code over and restarts the agent (asks for the Pi password):

```bash
sh setup/update_pi.sh revector@10.1.0.52
```

The dashboard runs as the service `fbs-dashboard` (set up by `sudo sh setup/dashboard_service.sh`). After a pull:

```bash
sudo systemctl restart fbs-dashboard
```

Run it by hand instead (stop the service first; Ctrl-C stops it and every tool it started):

```bash
sudo python3 dashboard/server.py
```

Tools are run by path from the repo folder, e.g. `python3 lte/decode.py`, `sudo python3 df/blade.py`,
`sudo python3 modems/doctor.py`. All DF self-tests: `python3 -m df.tests`.

After a front-end change the browser needs a hard refresh: **Cmd + Shift + R**.

Self-tests that need no radio:

```bash
sudo python3 umts/decode.py --selftest
```

```bash
sudo python3 df/blade.py --selftest
```

---

## 3. The dashboard (`dashboard/`)

`dashboard/server.py` = the web server (start here). `dashboard/tools.py` = tool registry (`TOOLS`),
`dashboard/supervisor.py` = starts/stops tools as process groups (logs to `~/field/logs`), `dashboard/logs/` =
reads each tool's log into results tables, `dashboard/state.py` = shared HERE / FIELD_DIR.
`dashboard/api/` = the page's API (`/api/v2/...`), one file per area: modems, pi, cells, decode, targets, auto,
array, settings (base), routes. `dashboard/web/` = the page: `index.html`, `app.css`, `js/core.js` ... `js/pages/*.js`
(plain JS, no framework, no CDN). See `dashboard/README.md` for the full file table.

Pages:

- **Overview** - counts, what is running, alerts.
- **Cells** - one table of every cell the modems or the SDR hear (2G/3G/4G/5G filter buttons, "targets only",
  "decoding only"). Each row has **DF**, **Decode** and a flag (make it a target). An SDR decode shows here
  only while that cell (or its channel) is on the Decode list.
- **Modems** - the three modem cards. Each Calyx has separate **2G / 3G / 4G** on-off buttons (any mix; several
  are scanned one after the other each loop); the Quectel has **5G / 4G**. **Start all** resets the usual split:
  Calyx 1 = 2G + 3G + 4G (also picks the DF cell in auto mode), Quectel = 5G + 4G, Calyx 2 off (one Calyx is
  broken - click a network on its card to use it again). A "Following the targets" card shows what each modem
  scans for the targets (9q). Each Calyx
  card has a USB picker (auto, or a fixed socket like 3-1). Tables: 4G / 2G / 3G cells (Calyx), 5G/4G (Quectel).
- **Targets** - cells you are hunting. Form (single row, or "add many at once" = repeated rows of the same
  boxes), auto-decode / auto-DF per target, JSON import (e.g. from Kestral; a server can POST
  `/api/v2/targets {"action":"replace","source":...}`).
- **Decode** - the decode service (below): start/stop, settings, the list of cells being decoded, the channels
  the blade hops, alerts, live output. Same form as Targets.
- **DF** - compass needle, bearing, per-burst readings, zero/calibration, DF a cell form.
- **Tools / scans** - every SDR scan tool with a target box and options (LTE 4G, GSM 2G, **UMTS 3G**, 5G NR,
  Wi-Fi, track tools, compare/sync tools). Results tables per tool.
- **Wi-Fi**, **System** (CPU, temperature, power, processes), **Files / logs**, **Settings** (region UK or
  not, blade roles by serial, decode/DF/auto settings, Pi link).

Form fields everywhere: Kind (any / 4G / 5G / 3G / 2G), Channel, **PCI / BSIC / PSC** (blank = every cell on
the channel), Cell ID, TAC / LAC, Operator, Label. Cell ID / TAC / operator are what you *expect*: a decode
that differs raises an alert. A cell nobody hears yet is saved as a target and acted on when a modem hears it.

---

## 4. Modem box (Pi) - `pi/agent.py`, `setup/update_pi.sh`, `setup/pi.sh`

The Pi runs the three modem scans and serves `/agent/status`, `/agent/modem`, `/agent/modems` on port 8010.
The mini PC syncs from it every couple of seconds (`dashboard/api/pi.py`) and forwards modem actions.
The Pi uses the same `dashboard/api/` code, so **both must be updated** after a change (`setup/update_pi.sh`).

- `modems/calyx_scan.py` - Calyx `AT^NETSCAN` scans. `--rat gsm|umts|lte|all`, and several at once
  (`--rat gsm umts`). `--usb 3-1` binds to one socket. `--pick` hands the strongest 4G cell to DF auto mode.
  A port lock (`/tmp/fbs_modem_<usb>.lock`) stops two scans sharing a modem.
  **Fixed:** a port that hung up mid-scan (modem reset / USB drop) used to spin at 100% CPU with
  the scan timer climbing forever; now it prints "the modem's port closed - waiting for the modem to come
  back", waits up to 60 s, else exits and the watchdog restarts it after 20 s.
  **Hung scans:** a scan with no answer after `--timeout` (now 180 s, was 600 s) counts as a hang: the modem's
  radio is restarted (AT+CFUN=0 / 1) and the loop carries on; 3 hangs in a row -> exit, the watchdog restarts it.
- `modems/quectel_scan.py` - Quectel 5G/4G scans (`--rat nr|lte|both`, `--uk`).
- Results: `~/field/modem_cells.csv` (`utc,rat,freq,pci_or_bsic,plmn,tac_or_lac,cell_id,enb,sector,level_dbm,rsrq,barred`),
  `~/field/modem5g_cells.csv`.
- **Auto-link:** the dashboard finds the Pi by itself (`dashboard/api/pi.py` `_pi_find`): the Settings address, then
  `fbs-pi.local` (mDNS), `fbs-pi`, `10.1.0.52`, then `avahi-resolve`; a candidate must answer `/agent/status` as a
  pi_agent. Not linked -> it looks every 15 s and links on its own (unless the link was switched off by hand:
  `manual_off`). After two failed syncs it looks for the address again (replug / new DHCP address). On the
  user's network the Pi was at 192.168.2.10 (DHCP), not 10.1.0.52.
- **Never run `setup/pi.sh` on the mini PC** (it renames the machine, installs the Pi agent and overwrites the
  time server). It now refuses unless `/proc/device-tree/model` says Raspberry Pi. Mini PC = `setup/timeserver.sh`.
- Watchdog (`dashboard/api/auto.py` `watchdog_tick`): a wanted modem job that died restarts after 20 s, max 6 times in 30 min.

---

## 5. SDR decoders (one BladeRF)

| Tech | Tool | Gives | CSV |
|---|---|---|---|
| 2G GSM | `gsm/scan.py` (`--band 900/1800/all`, `--arfcn`) | BSIC, operator, LAC, Cell ID | `gsm_cells.csv` |
| 3G UMTS | `umts/decode.py` (`--bands I VIII`, `--uarfcn`, `--loop`) | PSC, operator, LAC, RAC, Cell ID (RNC + C-ID), Ec/Io | `umts_cells.csv` |
| 4G LTE | `lte/decode.py` (`--uk`, `--earfcn`, `--dual`) | PCI, operator, Cell ID, eNB/sector, TAC, bandwidth | `lte_cells.csv` |
| 5G NR | `nr/decode.py` (`--bands n78 ...`) | PCI, beams, MIB, SIB1 (NCI, TAC) for standalone cells | `nr_cells.csv` |
| Wi-Fi | `wifi/decode.py`, `wifi/watch.py` | APs / devices, MACs | `wifi_aps.csv` |

LTE decoding uses a patched srsRAN (`pdsch_ue`, SIB1 soft combining, `sib1_regen`) built by `setup/ubuntu.sh`;
5G uses a srsRAN-based `nr_decode` helper. Track tools (`lte/track.py`, `nr/track.py`, GSM track) stay on chosen
channels: quick "still there" check each cycle, full decode every N cycles.

### 3G - `umts/phy.py`, `umts/rrc.py`, `umts/decode.py`, `third_party/pycrate`

- Records each band at 30.72 Msps, finds 5 MHz carriers, P-SCH search (robust z-score), brute-force primary
  scrambling code search on the CPICH (PSC 0-511), CFO + timing tracking, BCH (P-CCPCH, conv K=9 Viterbi +
  CRC16), RRC MIB / SIB1 / SIB3 decoded with a **bundled slim pycrate** (LGPL, `third_party/pycrate`, no install
  needed). Verified against OpenBTS-UMTS code (scrambling codes, PSC, BCH interleaving).
- Self-test: 3 synthetic cells (2 on one carrier, CFO, clock error, 2-path channel) all decode with full identity.
  Decodes down to about -9 dB wideband SNR (Ec/Io about -17 dB).
- First real scan (UK, bands I and VIII): no 3G carriers found - expected, UK 3G is mostly switched off.

---

## 6. Direction finding - `df/blade.py`

Two antennas on RX1/RX2 of one blade (same tuner = phase-coherent). Bearing = asin(dphi * lambda /
(2 pi * spacing)); antenna spacing must be under half a wavelength (dashboard warns). Calibration ("zero"):
point the array at the target, press Zero; stored per frequency in `~/field/df_cal.json`
(keys `lte:<earfcn>`, `gsm:<arfcn>`, `nr:<arfcn>`, `umts:<uarfcn>`, `wifi:<band>:<ch>`).

Gated modes (only the chosen cell's own signal feeds the bearing, so a clone or neighbour on the same channel
does not pull it): LTE EARFCN+PCI, GSM ARFCN+BSIC (`--stream`), 5G NR-ARFCN+PCI (`--stream`), Wi-Fi MAC, and
**3G UARFCN+PSC** (`df/blade.py --uarfcn 10737 --psc 123 --spacing 0.1`, CPICH-gated; self-
test: 24.6 deg for an expected 25). Per-burst readings: `~/field/df_bursts.csv`; readings: `~/field/df.csv`.

---

## 7. Decode service and targets - `dashboard/decode_service.py`, `core/gain_learn.py`

The decode service hops the blade round every cell on the Decode list (`~/field/decode_watch.json`): first
visit = full decode; later visits = quick check (0.2-0.5 s); full decode again every N seconds or when a cell
goes missing; a changed identity raises an alert. Units for LTE, NR, GSM and **UMTS** (added). Status:
`~/field/decode_status.json`, log `decode_log.csv`. `core/gain_learn.py` learns a starting gain per cell from
modem power. Targets (`~/field/targets.json`) with auto-decode / auto-DF are acted on by `dashboard/api/auto.py` `auto_tick`.

---

## 8. Change log (newest last)

1. Second Calyx on the dashboard: USB slot binding so two Calyx with the same serial each keep their own
   socket (`dashboard/api/modems.py` `slot_device`); clearer "no free Calyx" message.
2. All three modems on the Pi (power fix above).
3. **SDR 3G decode** (section 5) + dashboard tool "UMTS 3G", results table, 3G rows in Cells with DF/Decode.
4. **3G DF** per PSC (section 6), 3G in the DF form and Targets.
5. Decode service handles 3G cells.
6. Bundled pycrate fix (a missing `pycrate_asn1c` file made the 3G decoder fail on machines without pycrate).
7. Calyx networks as on/off buttons (2G/3G/4G, any mix); Quectel 5G/4G; Start all = usual 2G/4G/5G split.
8. Modem hang-up / 100% CPU fix (section 4).
9. "3G cells (Calyx)" table on Modems.
10. "Add many at once" = rows of the same boxes (+ add row, x remove) on Decode, DF and Targets; Targets keeps
    the JSON import. Shorter help text.
11. Cells page: an SDR decode only shows while the cell is on the Decode list (it used to stick forever from the
    old status file). 3G filter button (3G rows were hidden before), 3G in header counts and Overview.
12. Decode timings: every visit now logs air recorded (s), sample rate (Msps), samples, recordings, time getting
    the samples and processing time (`decode_log.csv` columns air_s, msps, samples, captures, radio_s, proc_s;
    counted by wrapping the radio's `.raw()` in `dashboard/decode_service.py`). Decode page: "Every visit" table shows them;
    each channel in "Channels the blade hops" has a **History** button (every visit + averages for full decodes
    and quick checks). Full decode is every N **seconds** (setting "Full decode every (s)", default 10), not every
    N visits; sooner if a cell goes missing.

---

## 9. Next steps (agreed / proposed)

1. **Set up the two new BladeRFs** (just arrived) - **decided plan in section 9b** (1 decode + 4-antenna MUSIC array).
2. **Fake base station alarm** (proposed, top pick): save a baseline in a clean area, then alert on a new cell
   not in the baseline, a known cell whose LAC/TAC or Cell ID changes, 4G vanishing while a strong 2G appears
   (downgrade), a cell far louder than its site normally is, a cell no neighbour lists.
3. Locate the transmitter: bearings + position (GPS or map pin) crossed on an offline map.
4. Modem health: last scan time, USB drop count per Calyx, warning when one keeps resetting.
5. Session report export (cells, alerts, bearings, decodes in one file).

### 3-blade plan (from `docs/system_spec_3blade.md`)

- Target: blade A = **decode** (identifies the cell, hands its fingerprint to DF); blades B + C = **one coherent
  4-antenna DF array**.
- A 4-antenna array across two blades needs **a shared reference clock and a sample-level trigger** cabled
  between them (BladeRF 2.0 micro clock out/in + trigger pins - confirm with Nuand docs), otherwise each blade
  only gives its own 2-antenna, mirror-ambiguous bearing. A GPSDO feeding all blades is the recommended clock
  (also gives time and position). Validate this on the bench before anything else.
- **USB bandwidth**: each blade wants its own USB3 controller; three blades on the mini PC's controller(s) may
  drop samples. Check with `lsusb -t`.
- Software today: blade roles are already set by serial in Settings (decode / df / spare); `df/blade.py` is
  2-antenna only. Four-antenna DF (combining two blades) is new work.
- Suggested order: (1) plug in, flash/update firmware, confirm each blade works alone (`bladeRF-cli -p`,
  `bladeRF-cli -e info`); (2) give roles: one decode, one DF, so scans/decode and DF run at the same time with
  no time-sharing; (3) the third blade either as a second decode blade (decode service + scans in parallel) or,
  once clock/trigger cables are in, the second half of a 4-antenna DF array.

---

## 9b. DECIDED: 1 decode blade + 2 blades as one 4-antenna DF array (MUSIC) - start here

Decision (user, December 2026): **blade A = decode only** (finds and identifies the target cell, hands its
fingerprint to DF); **blades B + C = one 4-element coherent DF array** (2 antennas each), direction found with
**MUSIC** (plus a simple beamformer / ML estimate alongside it as a cross-check).

### Why MUSIC, and what it needs

- MUSIC splits the 4x4 covariance of the antenna signals into signal and noise subspaces and scans the array
  manifold for the directions orthogonal to the noise subspace. With 4 elements it can resolve up to 3 sources
  at once: the target **plus** a strong reflection, or the target **plus** a clone/fake on the same channel and
  ID - exactly the cases where today's 2-antenna phase comparison gets pulled.
- For a single clean source a plain beamformer / ML fit is just as accurate; keep both and show both.
- Feed MUSIC the **gated** signal (only the target cell's own known reference: LTE CRS/PSS/SSS for the PCI,
  GSM SCH/FCCH for the BSIC, 3G CPICH for the PSC, 5G SSB for the PCI) - the same gating `df/blade.py` already
  does for 2 antennas. Snapshots = per-antenna channel estimates on the reference (per symbol / per subcarrier
  group / per burst), so co-channel neighbours with a different ID are already removed before MUSIC.
- Reflections are **coherent** with the direct path and break plain MUSIC: use forward-backward averaging /
  spatial smoothing (ULA) or frequency smoothing across subcarriers (works for any geometry, LTE/5G/3G are
  wideband) to decorrelate them.
- Source count: estimate from the eigenvalues (MDL/AIC), cap at 3.

### Array geometry

- **4 antennas in a square / circle (UCA)** - full 360 deg with no front/back mirror. Recommended.
- 4 in a line (ULA) - easier smoothing but a 180 deg front/back ambiguity (a 2-blade line is just a better
  version of what we have now).
- Spacing: under half a wavelength between neighbours at the band in use (table in
  `docs/system_spec_3blade.md`); one array cannot be ideal for 800 MHz and 3.5 GHz - plan per-band spacing or an
  adjustable mount. Every antenna position is entered in a config file (the manifold is built from it).

### Hardware the array needs (bench-test first, before any code)

1. **Shared reference clock** to blades B and C (one blade's clock out to the other's clock in, or a GPSDO /
   10 MHz reference into both). CONFIRM the exact BladeRF 2.0 micro clock in/out method (`clock_sel`,
   `clock_out`, 10 MHz `refin`) and connectors with Nuand's docs.
2. **Sample-level trigger** between B and C so all 4 channels start on the same sample (BladeRF trigger pins on
   the mini expansion header, `bladeRF-cli` `trigger` commands / `bladerf_trigger_*` API). CONFIRM pins/cable.
3. **Phase calibration at every tune.** Even with a shared clock, each AD9361 picks a new random LO phase every
   time it retunes, so the B-vs-C phase offset must be measured after each frequency change. Plan: a known signal
   fed equally to all 4 inputs (a 4-way splitter + couplers or RF switches; the source can be **blade A's TX**
   or a small signal generator) - measure the 4 phases/gains, store, then switch back to the antennas. A known
   source at a known bearing (a mast you have already located) is the fallback.
4. **4 matched antennas + equal cables**; any fixed cable/gain difference is taken out by step 3.
5. **USB**: three blades streaming at once; each should have its own USB3 controller (`lsusb -t`). The mini PC
   may not have enough - test sample drops at the target rate before trusting it.
6. Optional but recommended: **GPSDO** (clock for all three blades + time + position for mapping bearings).

### Software work, in order

1. Initial setup: all 3 blades seen (`bladeRF-cli -p`), firmware + FPGA updated, each works alone; serials
   noted; roles set in Settings (A = decode, B + C = df).
2. Clock + trigger cabled; a 2-blade capture tool that starts B and C on one trigger at the same rate/frequency
   and saves 4-channel IQ (SigMF). Check with the splitter: the 4 phases must be stable over minutes.
3. Calibration routine (per frequency, after every tune) and its store (extends `df_cal.json` to 4 channels).
4. Array config (positions), manifold, MUSIC + beamformer, source count, smoothing; a synthetic self-test
   (simulated 4-channel signals: one source, source + reflection, source + clone) like the existing DF self-tests.
5. Hook into `df/blade.py`'s gated paths (LTE / GSM / 3G / 5G / Wi-Fi), the decode->DF handover from blade A,
   and the DF page (360 deg compass, MUSIC spectrum plot, number of sources, both estimates).
6. Field test against a known mast; then bearings + position -> location (map).

---

## 10. Known pitfalls

- RX1 and RX2 on one blade share the tuner (same frequency/rate) but have independent gains.
- `bladeRF-cli rx config n=` counts samples of both channels; set gains after `rx config`.
- GSM gain 40 dB overloads at home; 20 dB default.
- Two Calyx share one serial: bind by USB socket, not serial.
- A Calyx shows as 2ecc:3001 "WUKONG" while booting; if it stays like that it is boot-looping (power).
- `AT^NETSCAN=... -> ERROR` now and then is harmless (modem busy); every loop is not.
- The "x clear" above each table only hides rows on screen; Remove / Clear the watch list changes real state.
- Front-end changes need a hard refresh.

## 11. Working conventions

- Plain language in docs, messages and the dashboard.
- Commands to type on the rig: each in its own code block, ready to copy.
- Test before saying it works; say plainly what was tested on real hardware vs simulated (`python3 -m tests`).
- After pushing: git pull on the mini PC, setup/update_pi.sh if the Pi is affected, restart fbs-dashboard, hard
  refresh the page.


## Decode page: time explanations
Every time column on the Decode page has a hover tooltip, and a "What the times mean" box (click to open) sits under the tables. Took = Record + Processing; Processing = Check/search + Decode; Record < Air because the radio streams non-stop; full decode every N seconds (default 10), not every N cycles.

## Modem connectivity: modems/doctor.py
`sudo python3 modems/doctor.py` on the Pi (from ~/fbs-upload after setup/update_pi.sh) checks power (vcgencmd get_throttled, usb_max_current_enable), USB drops in the kernel log (-71, disconnect, over-current), each modem's USB position/speed/autosuspend, ModemManager/brltty, who holds each port, AT on free ports, the Modems page USB bindings, and the agent + modem logs, then prints a SUMMARY. `--fix` applies the safe fixes (USB current, ModemManager ignore rule, autosuspend off udev rule, brltty masked, Calyx driver). Also: a Calyx slot bound to a USB socket that is now empty falls back to a free Calyx (dashboard/api/modems.py slot_device) instead of failing for ever.

## Soak test: tools/rig_watch.py (mini PC)
`python3 tools/rig_watch.py` (or under nohup; log at ~/field/rig_watch.log) polls the Pi agent (10.1.0.52, then fbs-pi.local), the dashboard /api/v2/live, the Pi clock offset and this PC's IPv4 addresses every 3 s and prints only changes: link lost/back with gap, modem stopped / restarted by itself (uptime went down) / gone from USB, jobs started/stopped, addresses added/gone. Ctrl-C prints a summary. Used for the no-internet-sharing test: Mac on manual 10.1.0.50/24, SSH and dashboard by 10.1.0.x addresses only (the 192.168.2.x DHCP addresses from the Mac's sharing disappear when the lease ends), Settings -> Modem box = 10.1.0.52.

## Modem never stays off after a reset (modems/calyx_scan.py + watchdog)
A Calyx that resets / drops off the USB used to make modem_scan exit after 60 s (Calyx boot can take longer), and the watchdog gave up after 6 restarts in 30 min, so the modem stayed "off (exit 1)". Now: `wait_for_modem()` waits as long as it takes (status line every 30 s), reloads the driver and soft re-plugs the modem's USB socket (`/sys/bus/usb/devices/<usb>/authorized` 0 -> 1, `usb_rebind`) every 2 min (5 min after 10 min); 3 hung scans in a row -> re-plug + wait instead of exit; `--loop` start-up waits too instead of "No modem AT port found"; the new port name is kept after a reconnect; the watchdog backs off to one try every 5 min instead of giving up. Field note: on both Pis the drops were on USB 3-1 - swap the Calyx / cable / socket to see whether it follows the modem.

## Dashboard as a service (mini PC)
`sudo sh setup/dashboard_service.sh` installs fbs-dashboard.service (root, SUDO_USER=revector, LD_LIBRARY_PATH=/usr/local/lib, Restart=always, enabled at boot). After that do NOT run dashboard/server.py by hand; after a pull: `sudo systemctl restart fbs-dashboard`; log `journalctl -u fbs-dashboard -f`.

## Pi agent: modems stay off at boot
pi/agent.py no longer starts the modems when it starts (Pi power-on / agent restart / setup/update_pi.sh). The Pi still links to the mini PC by itself; start modems from the Modems page (switch or Start all). `--start` brings back the old behaviour. Mini PC: one link every time, http://revector-pc.local:8000 (avahi); dashboard is a service (setup/dashboard_service.sh, once).

## Faulty Calyx found (14 Dec) + auto slot moves
Doctor runs proved one Calyx is faulty: "device descriptor read/64, error -71" followed that modem across sockets, cables and with the Quectel unplugged; the other Calyx works on the same cable/socket. Try flipping its USB-C plug / cleaning the socket, else replace it. Code: a slot with USB "auto" passes `--usb X --usb-auto`; if nothing answers at X for 60 s, the scan takes any other free Calyx (port lock prevents sharing).
Confirmed 14 Dec: the faulty Calyx fails ALONE on the Pi ("new full-speed", "Device not responding to setup address", error -71) - hardware, replace it. quectel_scan's USB reset no longer warns about every non-device sysfs entry.

## 9c. DF array hardware plan (cal-bus version) - review notes (15 Dec)
Proposed: SDR A = decode + 38.4 MHz clock master + TX1 calibration source; SDR B + C = 4 RX channels; TX1 -> attenuators -> 1:4 splitter (In-Stock Wireless PD1140) -> 5x HMC849A SPDT switches (CAL / ANT) -> 4 RX; per-tune cal burst -> cal_weights -> decode-gated MUSIC/Capon. Verdict: right approach (same as 9b), with gaps:
1. PD1140 is 0.7-2.7 GHz only: no n78 3.3-3.8 GHz, no 5 GHz Wi-Fi. Need a wider splitter (e.g. 0.6-6 GHz) or accept the band limit.
2. Sample-time alignment between boards B and C is not covered: a single cal tone only fixes phase at one frequency; a timing offset between boards gives a phase slope across a 10-20 MHz LTE/NR channel. Use the bladeRF trigger lines to start B and C together, and/or a wideband cal burst (noise/chirp) to measure per-channel delay + phase. Re-cal after every stream (re)start, not only retunes.
3. Cal covers splitter -> switch -> RX only, not antenna cables / antennas / switch ANT-vs-CAL difference: need a one-time per-band offset table (known source at a known bearing), equal-length antenna cables, and ideally an array-manifold calibration on the vehicle roof.
4. Clock: do not let the decode blade's restarts glitch the clock for B/C; prefer a standalone 38.4 MHz (or 10 MHz GPSDO) source through an ACTIVE fan-out buffer to all three. Pick one scheme: 38.4 MHz direct to CLKIN (clock_sel external) OR 10 MHz into the ADF4002 reference input - the plan mixes both.
5. Switch control: the HMC849A control lines need a driver (USB GPIO e.g. FT232H, or bladeRF expansion GPIO); add a read-back / tone check so "stuck in CAL" is caught.
6. Antenna spacing: one 4-element square/UCA cannot be ideal from 800 MHz to 2.7 GHz (half-wavelength 18.7 cm vs 5.5 cm); pick the band set or use two arrays.
7. Keep the TX cal path heavily attenuated (40-60 dB) and only enabled with switches in CAL, so nothing is radiated on licensed bands.

## 9d. DF array - DECIDED for now: existing hardware only (15 Dec)
3 bladeRF 2.0 micro (A = decode + cal TX + clock master, B + C = 4 RX), In-Stock PD1140 or PD2140 4-way splitter (698-2700 MHz, 4 deg / 0.2 dB max balance), equal-length cables. No RF switches, GPSDO or external attenuators yet (upgrades later only if needed).
- Clock: daisy chain A CLKOUT -> B CLKIN, B CLKOUT -> C CLKIN (clock_sel external on B and C, clock_out on A and B). Trigger: J51 pin 1 + pin 3 (GND) wired between all three.
- Cal without switches = manual: unscrew the 4 cables at the ANTENNA end and plug them into the splitter outputs (so cal covers cables + blades), A TX1 -> splitter input with TX attenuation at max (AD9361 ~90 dB range; no external attenuator needed on the bench). Then move the cables back to the antennas WITHOUT retuning or restarting the streams. Any retune / stream restart = recal. So field use is one frequency per calibration until switches are added.
- Never connect A's TX to an antenna.
- Software to write: df/array/check.py (turn-on checks: lock, drift, phase offset, jitter, B-vs-C timing via wideband burst) and df/array/bearings.py (persistent 4-ch stream, cal weights incl. per-channel delay, target-gated MUSIC/Capon, bearing to dashboard).

## 9e. DF array software - WRITTEN, waiting for the blades (15 Dec)
New files only, nothing in the running system changed: the array maths + blade streaming (now `df/array/` and `df/radio/`), `df/array/check.py`, `df/array/bearings.py`.
- `python3 -m df.tests array` (no hardware, ~1 min, 12 checks): calibration recovers lag / delay / phase / gain; a missing clock lead is caught (drift); MUSIC; 2G BSIC, 3G PSC, 4G PCI (incl. a clone at a second bearing), 5G PCI gated bearings among other cells; the real streaming code against a pretend libbladeRF (B/C line-up, unshared clock FAILs, blade A busy message).
- `python3 df/array/check.py --sim` / `python3 df/array/bearings.py --sim` show the steps without hardware.
- Blade roles: `--a/--b/--c SERIAL --save` -> `~/field/array.json`; otherwise A = the dashboard's decode blade, B/C = the others in serial order.
- Clock: `--clock chain` (default) sets A clock out, B external in + out, C external in; B/C go back to their own clock on exit. `--clock own` only for testing (drift FAILs).
- J51 trigger NOT used: the calibration's cross-correlation measures B-vs-C start offset to the sample (and the fraction), and per-block timestamps zero-fill any USB gap so the line-up holds. Wiring J51 does no harm.
- Cal: A TX1 at its lowest gain (`--tx-above-min N` to raise), random wideband signal, 0.25 s; A is opened only for ~2 s, so the decode can keep A - if the decode is holding A, stop it for the cal (clear message), or `--cal-tx none` + own signal into the splitter.
- array_df: one frequency + gain per run (retune / gain change / restart = recal). Square array default (0 deg = B-RX1/B-RX2 edge = front, clockwise, 360 deg), `--geometry line|custom`, `--spacing` metres, `--method music|capon`, `--average N`. Output `~/field/array_df_live.json` (latest, with a 5-deg spectrum for a polar plot) + `~/field/array_df.csv`, cal kept in `~/field/array_cal_last.json`, check report `~/field/array_check_last.json`.
- Dashboard: **Array (3 blades)** page (`dashboard/web/js/pages/array.js`, `dashboard/api/array.py`). Jobs `array` (df/array/bearings.py --control) and `array_check` (df/array/check.py --control [--splitter]); cable steps are buttons (tools wait on ~/field/array_go.json, report in ~/field/array_state.json). Jobs refuse to start with < 3 blades, so the one-blade system is untouched. Blade roles A/B/C picked on the page -> ~/field/array.json. While a cal needs A (`needs_a` in the state), array_tick stops the decode and starts it again right after. Clashes: array vs DF/SDR tools on B or C (or with no role) blocked; decode on A allowed. `FBS_ARRAY_SIM=1 python3 dashboard/server.py` = the page with a simulated array (no blades) for trying the steps.
- Splitter port test: `df/array/check.py --splitter` (or the page's Splitter test button) - the 4 cables go round the 4 ports in 4 steps, each port's phase / level solved by least squares (~/field/splitter.json per MHz, used within 60 MHz) and taken out of every later calibration. Normal cal must then be channel k on port k (B-RX1->1, B-RX2->2, C-RX1->3, C-RX2->4). Self-test: 3.2 deg error -> 0.00.
- array_df Recalibrate (page button) = splitter -> cal -> antennas again on the SAME streams.
- Not done yet: blade A decode + cal TX in one process (the decode is paused a few seconds instead).
- When plugged in: `bladeRF-cli -p` (serials), `lsusb -t` (all on USB 3 / 5000M), then array_check, then array_df.

## 9f. DF code split into a library: df/ (15 Dec)
The old 3,600-line `df/blade.py` and the array code are now a package. Behaviour and commands are the same:
`df/blade.py ...`, the array self-test, `df/array/bearings.py`, `df/array/check.py` all work as before. `df/blade.py` (and the old `df_array.py`, removed in 9g) are thin front doors that re-export every old name, so `decode_service`, `gain_learn`, `nr_track`,
`webapi` and `webdash` did not change (checked: no missing names).

    df/api.py        simple front door for other programs: frequency(), sample_rate(), pair_bearing(),
                     calibrate(), check(), make_cal(), find_bursts(), array_bearings(), open_array()
    df/consts.py     constants          df/channels.py  ARFCN / GSCN / NR-ARFCN -> MHz
    df/dsp.py        shared DSP         df/bearing.py   2-antenna bearing      df/cal.py  2-antenna cal file
    df/output.py     printing / live json
    df/gate/         find the target's bursts: lte, nr, gsm, umts, wifi
    df/run/          the 2-antenna run modes: target, freq, lte, nr, gsm, umts, wifi, watch
    df/array/        4-antenna array: geometry, doa (MUSIC/Capon/Bartlett), cal, gating, config, control, workflow
    df/radio/        bladerf (Lib, Blade), stream (Rx/Tx threads), array (ArrayRadio), sim (SimRadio, fake lib)
    df/tests/        self-tests: python3 -m df.tests [basic wifi lte nr gsm umts array]

All self-tests pass after the split (same bearings as before).

## 9g. Files reorganised into folders + dashboard split (15 Dec)
Every tool moved out of the top folder into a folder by what it does. Behaviour is the same; only paths changed.

    core/     shared code: common.py, pcap.py, gain_learn.py, cell_freq.py
    gsm/ umts/ lte/ nr/ wifi/   decoders and scanners per technology (e.g. lte/decode.py, gsm/scan.py)
    df/       direction finding (blade.py, handover.py, array/check.py, array/bearings.py, api.py, tests)
    modems/   calyx_scan.py, quectel_scan.py, probe.py, lock.py, timing.py, doctor.py
    sdr/      lime.py, iq_stream.py, sigmf_join.py, hackrf_capture.py
    tools/    compare_scan.py, sync_check.py, rig_watch.py, spectrum_check.py
    dashboard/  server.py (start), api/ (one file per area), logs/, web/ (js split per page), terminal.py
    pi/       agent.py        setup/  every install script        native/srsran/  C helpers (was "osprey 2")
    docs/     HANDOVER.md, NOTES.md

- Run tools by path from the repo folder (`python3 lte/decode.py`); each runnable file puts the repo folder on
  sys.path itself. Imports are absolute (`import lte.decode as L`, `import core.common as C`).
- `df_array.py` removed: use `python3 -m df.tests array`. `webapi.py` and `web/app.js` removed (split).
- `webdash.py` is now a small stub that starts `dashboard/server.py`, so the old service unit keeps working.
- New `setup/pi_service.sh` installs the Pi agent service; `setup/update_pi.sh` now replaces the Pi's copy
  completely and re-runs it.
- `dashboard/api/__init__.py` and `df/array/__init__.py` load their parts lazily (avoids import loops).
- Checked here: every module imports (GSM ones need GNU Radio), all self-tests pass, the dashboard in
  `FBS_ARRAY_SIM=1` mode loads all 12 pages + /classic with no errors, array check/run jobs start.
  Not checked here: real blades, modems, GNU Radio GSM tools, srsRAN binaries.
- One-time on the mini PC after pulling: `sudo sh setup/dashboard_service.sh` (points the service at
  `dashboard/server.py`), then `sh setup/update_pi.sh revector@10.1.0.52`.

## 9h. Rig check page (15 Dec)
New dashboard page **Rig check** (`dashboard/api/rigcheck.py`, `dashboard/web/js/pages/rigcheck.js`): one list of
every part, green / blue (info) / amber / red, each problem with a one-line fix. Groups: Mini PC (root, ~/field
writable + free space, CPU temp, memory, clock sync), BladeRF (count, USB 3 speed per blade, roles set but blade
missing, libbladeRF, which tools hold a blade), Modem box (answers, clock offset > 2 s, temperature), Modems (plugged
in, scan crashed, running but no new cells for 10 min), Tools (jobs that stopped with an error, decode service stale),
Software (srsRAN pdsch_ue / nr_decode / mib_stream built, GNU Radio, bladeRF-cli). It only reads (sysfs, files,
dashboard state). **Test blades** runs `bladeRF-cli -d *:serial=X -e version` on each blade no tool is using.
`/api/v2/live` carries `rig` (counts, re-checked every 30 s) for the menu badge. Tested here with no hardware and
with faked Pi / modem states; not yet on the real rig.

## 9i. Self-healing (15 Dec)
`dashboard/api/heal.py`, run every 5 s next to the watchdog (mini PC loop in `api/auto.py`; the Pi agent runs the
modem fixes with `heal_tick(sup, pc=False)` and reports its log in its status). The watchdog already restarts a
wanted job that died; heal adds:
- stuck job: a wanted modem scan silent 15 min, or the decode service with log AND status quiet 5 min -> restart
  (max 3 an hour, then "gave up for now").
- modem re-plug: a modem job restarted 3+ times in 30 min while its device is on the USB -> sysfs `authorized` 0/1
  (max 2 an hour per modem; not on the mini PC when the modems are on the Pi).
- blade re-plug: the decode service restarted 3+ times in 30 min, no other tool on a blade -> re-plug the decode blade.
- hot CPU: >= 92 °C for 15 s with boost on -> boost off (stays off).
- ModemManager active where modems are plugged in -> systemctl stop (setup/modem_ignore.sh stops it for good).
- tool logs over 100 MB -> trimmed in place to the last 10 MB.
Setting `heal.enabled` (default on), switch on the Rig check page; it is sent to the Pi too. Tested with a fake
supervisor (each fix, cool-downs, hourly limits, off switch) and in the simulated dashboard; not yet on the real rig.

## 9j. One-blade coherence test, fans, CPU load, more Rig check (16 Dec)
Things that work with the hardware there is now (one blade, two working modems):
- `df/coherence.py` (Tools page: "Phase coherence (1 blade)"): bench test for the DF hardware with ONE blade.
  TX1 -> splitter in, splitter out 1 -> RX1, out 2 -> RX2, 50 Ω caps on the spare outputs, no antennas. Stop the
  decode first (it needs the blade). Checks frequency lock (250 kHz tone found within 50 Hz), drift, phase offset
  RX1 vs RX2, jitter and repeatability against the array limits. `--watch MIN` logs the phase every 30 s with the
  blade and CPU temperature to `~/field/coherence_watch.csv` and says how many degrees it moves per °C and how
  often to recalibrate. Covers the board's "Phase coherence" items (lock health, drift, inter-channel offset,
  stability) on one blade now; the same checks run across blades in `df/array/check.py` later.
  Self-test: `python3 -m df.tests coherence`.
- Fans: removed later (see 9n) - the mini PC's fan is not visible to Linux. Self-heal: >= 92 °C -> boost off.
- CPU load / temperature: the decoders do their heavy work in ONE thread, so one core runs flat out at full
  boost (~4.3 GHz) while the total is low - that is why it runs 85-90 °C at "low CPU". Normal for this kind of
  code, not the PC failing to share the load; boost off is the biggest cure. Rig check now says this when it
  sees it and names the busy process.
- Rig check additions: which USB controller each blade is on (warns when two blades share one), blade
  temperature (warn >= 80 °C), CPU load, Pi power (`vcgencmd get_throttled` from the Pi agent: under-voltage
  now = red, since boot = amber). "Test blades" also reads back clock source / clock out / RF chip temperature.
Tested: self-tests (array + coherence), Rig check items with fake data, simulated dashboard pages, no JS
errors. Not yet on the real rig. Needs 2 × SMA 50 Ω terminators for the splitter.

## 9k. GPS + heading (ZED-F9R), compass bearings, "where is it?" (16 Dec)
New folder `gps/` (README there). The SparkFun ZED-F9R plugs into the mini PC by USB-C.
- `gps/reader.py` (Tools: "GPS + heading (ZED-F9R)"; the dashboard starts it when the board appears, stays
  stopped if someone stops it until re-plugged). Switches on UBX NAV-PVT / NAV-ATT / ESF-STATUS (RAM + BBR only)
  and writes `~/field/gps.json`, `gps_track.csv`. It tails `df.csv` (one blade) and `array_df.csv` (array) and
  writes every new reading with position, heading and compass bearing to `~/field/df_fixes.csv` - so no DF tool
  had to change. Heading: fused (F9R IMU + GNSS, also parked once calibrated by driving) > course over ground
  (moving > 2 m/s) > typed in. One blade: two compass bearings (front / mirror behind).
- `gps/locate.py`: grid search for the point that best fits the compass bearings, mirror-aware and outlier-capped,
  with a 95 % area; writes `locate.json` + `locate.kml`. Self-test finds a made-up mast within ~30 m.
- DF page: compass bearing under the bearing, "GPS and heading" card (fix, heading, source, offsets for the one
  blade and the array, heading by hand), "Where is it?" card with an offline SVG map (track, bearing lines,
  best fit, 95 % circle). Settings `gps.df_offset / array_offset / manual_heading / auto`.
- Rig check "GPS" group: plugged in / reader running / fix / heading source / NMEA-only / PC clock vs GPS time /
  ModemManager. `setup/modem_ignore.sh` now also tells ModemManager to ignore u-blox (1546).
- Tested: `python3 -m tests gps` (message decoding split across reads, heading choice, true + mirror bearings,
  DF tagging with interpolation, locate), and the simulated dashboard end to end (simulated drive + made-up DF
  readings -> located within a few metres). Not yet with the real board. Set the antenna offset on a known mast.

## 9l. LimeSDR works next to (or instead of) the BladeRF (16 Dec)
Before: `SDR=lime` by hand for the decoders only, one channel. Now:
- `sdr/lime.py`: two receive channels on a LimeSDR USB (`--dual`, all the two-antenna DF in `df/run/*`), a
  nonstop stream (`LimeStream`, used by `sdr/iq_stream.open_stream` with SDR=lime: track/stream modes),
  `list_limes()` from sysfs (1d50:6108 USB, 0403:601f Mini), `soapy_ok()`, `--check`, `--selftest`.
  LimeSDR Mini (1 RX) refuses two-antenna work with a clear message.
- Dashboard: Settings "LimeSDRs" table (job per serial, `settings.limes`); `hardware.radio_for(tool)` picks the
  Lime when its job matches, or when no blade is plugged in; the supervisor sets SDR=lime + LIME_ARGS=serial=...
  for those tools. Blade conflicts are per radio (a Lime job and a blade job run at the same time). The array and
  coherence test are blade-only (`blade_only` in TOOLS). Rig check "LimeSDR" group (software, USB 3, channels,
  job that suits it). Self-heal re-plugs the Lime if the decode service runs on it.
- Fixed: the dashboard counted any USB serial device as a modem, so the GPS board would have shown as one.
- Tested with a fake SoapySDR (`sdr/fake_soapy/`): 2-channel phase, stream + retune (RX_L -> RX_H), Mini limits, and
  a whole `df/blade.py` run on the "Lime" giving the bearing the geometry predicts; routing / conflicts / tool
  environment with pretend hardware; Settings and Rig check pages. BladeRF self-tests all still pass.
  Not yet with a real Lime.


## 9m. Libraries with an api.py each, one test command, wording pass (16 Dec)
Goal: any folder can be lifted into a future project and used through a short, stable set of calls.
Guide: `docs/LIBRARIES.md` (layers, each library's API and dependencies, how to reuse one).
- Every library has an `api.py` front door: `core`, `sdr`, `gps`, `modems`, `lte`, `gsm`, `nr`, `umts`, `wifi`
  (`df/api.py` already existed). Each starts with a usage example.
- Layers: core → sdr / gps / modems → lte / gsm → nr / umts / wifi → df → programs (dashboard, pi, tools, tests).
  A library imports only from lower layers; `tools/check_layers.py` enforces it (one allowed exception:
  the program `nr/track.py` uses `df/`).
- Moves to make the layers hold (old import names still work where code outside used them):
  - BladeRF / LimeSDR capture (`LibRadio`, `capture_raw`, `to_iq`, `RADIO`, `CAPTURE_T`) moved from
    `lte/decode.py` to `sdr/radio.py`; `lte/decode.py` re-exports the names.
  - The decoder → DF target file moved from `df/handover.py` to `core/df_target.py`.
  - 3G and 5G band tables moved into `core/cell_freq.py`; `cpu_temp()` into `core/common.py`
    (`df/coherence.py` no longer imports the dashboard).
- `python3 -m tests` runs every self-test (layers, APIs, DF, GPS, locate, Lime, LTE, 5G, 3G, Wi-Fi);
  `python3 -m tests quick` skips the slow ones; `python3 -m tests gps lime` runs just those.
  `python3 -m df.tests` is now DF only.
- Wording pass over READMEs, docs and comments: consistent with the current files and commands, no personal
  names, no informal notes.

## 9n. Fan control removed (16 Dec)
`sensors-detect` on the mini PC found no fan sensor: the fan is run by the board's embedded controller (ITE, chip
ID 0x5570), which has no Linux driver, so software can neither read nor set it. Removed: `sysmon.fans()` /
`set_fans_full()`, the System page "Fan full speed" switch and fan list, the Rig check "Fan" row, and the self-heal
fan step. Kept: the CPU temperature check (warn 80 °C, bad 90 °C) and self-heal turning CPU boost off at 92 °C.
If it runs hot: BIOS fan mode Performance / Full (Del or F2 at power-on).

## 9o. Array page hidden until the 3 blades are set up (17 Dec)
The "Array (3 blades)" menu entry is hidden by default. **Settings → Automatic actions → "Show the Array (3 blades)
page"** brings it back (saved as `array.show` in `dash_settings.json`; the live data carries it as `array_page`).
While hidden, opening `#array` goes to Overview and Rig check no longer says "the 4-antenna array needs 3".
Nothing else about the array changed: its code, settings and tests are as before.

## 9p. Decode service decodes 4G like the LTE scan (17 Dec)
Field finding: driving, the LTE scan (`lte/decode.py`) identified cells nearly every loop while the decode service
mostly failed. Same decoder (`decode_cell`, srsRAN) - the difference was around it. Fixed in `lte/track.py` (which
the service runs per 4G channel) and `dashboard/decode_service.py`:
- **Width:** the service recorded every 4G channel at 15.36 Msps (only 10 MHz wide). A 15 / 20 MHz cell (most
  band 3 / 7, e.g. EE EARFCN 1617) then decodes its MIB but almost never SIB1 (Cell ID / TAC / operator), which is
  spread over the whole width. Now each channel is recorded at its cell's width once the MIB gives it (7.68 /
  15.36 / 23.04 / 30.72 Msps); 4G channels are visited grouped by rate, so the stream restarts at most once per
  rate per round. The stream's rolling buffer is capped at 500 MB (2.0 s at 30.72 Msps on two antennas).
- **Gain:** the gain is levelled before every recording that is decoded (`L.auto_gain`, up to 3 re-records, aim
  half full scale), and between visits the scan's targets (`L.better_gain`) replace the old +-6 dB at the extremes.
- **Antennas:** always both (`--rx1-only` to override; the Decode page's tick box is gone). A one-channel radio
  (LimeSDR Mini) falls back to RX1 by itself.
- **Retries:** an unidentified cell is retried every visit for 10 tries, then every 3rd visit (was 3, then every
  10th). A re-check that misses is repeated on the next visits (up to 3) instead of 10 s later; the last identity
  is kept meanwhile.
- **Why:** a failed decode is written to the visit log and console ("not decoded: PCI 430 MIB only - SIB1 failed").
- Test: `python3 tests/decode_service.py` (in `python3 -m tests`): the real service and tracker against a pretend
  radio and srsRAN that only decode a 20 MHz cell from a wide, levelled, two-antenna recording. The old code fails
  9 of its 11 checks; the new code passes all. **Not yet checked on the rig**: run the service on 1617 and compare
  the share of successful full decodes with before.
- The LTE "track carrier" tool uses the same `lte/track.py`, so it gets the same width / gain / retry behaviour.

## 9q. Modems follow the targets, target pop-ups, SDR power baseline (17 Dec)
- **Two modems for now:** one Calyx is broken, so the usual split is Calyx 1 = 2G + 3G + 4G and Quectel = 5G + 4G;
  Calyx 2's role is "off" (Start all skips it, Rig check shows it as not in use). Press **Start all** once after
  updating to move to the new split.
- **Modems follow the targets** (`modems/plan.py`, switch on the Targets page, on by default): the dashboard works
  out from the targets what each modem should scan and writes `~/field/modem_plan.json` (sent to the Pi every
  change and every minute - needs the Pi updated). The scans read it every pass. A 4G target puts both modems on
  4G, the Calyx only on the target's band (`AT^NETSCAN=2,<band>`, quicker). 2G / 3G targets scan all of 2G / 3G:
  this Calyx firmware refuses a band for 2G (error 50 - found earlier, see `modems/timing.py`). 5G targets set the
  Quectel's 5G band list (earlier note: the RG255C was once seen to ignore the list, and a sweep straight after a
  band change came back empty - so it changes only when the plan changes, waits 5 s, and goes back after). Every
  6th pass is the usual scan so other cells are still found. A running modem picks up a new plan at its next pass.
- **Pop-ups:** when a target is heard (first time, or again after 5 min quiet) every page shows a red pop-up with
  the cell, power and who heard it, buttons Open target / Decode / DF it, and a beep. It stays until dismissed and
  does not come back after a reload.
- **Targets page:** "Searched by" (which modem scan looks for it), Modem dBm vs **SDR dBm**, matched cells /
  decode / DF link to their pages, and the plan with the follow switch.
- **Power baseline:** the blade's level minus its gain (dB) does not change when the gain moves; the band's
  learned offset (`core/gain_learn.py`, from pairs the decode service records next to the modems) puts it on the
  modem's dBm scale: `SDR dBm = level - gain - offset(band)`. Shown on Cells and Targets ("SDR dBm", the
  difference in brackets); empty until a band has 3 good pairs. `G.modem_scale()`.
- Test: `python3 tests/modem_plan.py` (in `python3 -m tests`, 27 checks): plan rules, the real Calyx and Quectel
  scans against pretend modems, the plan file, Calyx 2 off, one pop-up event, the baseline sum. **Not yet checked
  on the rig.**
- **Targets page = one place per target** (later the same day): click a target and the top of the page shows its
  header (heard?, modem and SDR dBm, **DF it / Decode it**, auto ticks) and three cards: **Modems** (what each
  scans for it, running?, last line, the cells heard), **Decode** (every identity field, heard x of y visits,
  decode / check times, gain and level, alerts) and **DF** (bearing on a dial, compass bearing with GPS,
  confidence, Stop DF). The form, import and automatic settings moved into "Add targets" lower down (open when
  there are no targets). The pop-up's Open target jumps to that target. `targets_state(sup, sel)` /
  `target_focus()` in `dashboard/api/targets.py`.

## 9r. SDR measures each cell's RSRP, bands picked by hand, Quectel 4G bands (18 Dec)
- **Per-cell SDR power (`lte/rsrp.py`):** the decode service now measures the decoded 4G cell's own RSRP from its
  reference signals (port 0, symbols 0 and 4, divided by the known sequence; one timing slope over the whole
  recording, then the average of neighbouring-subcarrier products, so noise and other cells mostly cancel). It
  reads the cell itself, not the whole channel, so it still works under a stronger cell (self-test: a cell 20 dB
  under another one). Measured on antenna 1. Output: dBFS per resource element, SINR, and a "reliable" flag.
- **Matching the modem:** RSRP minus gain does not move with the gain, so `SDR dBm = RSRP - gain - offset(band)`.
  The offset is learned per band from pairs (SDR RSRP next to the modem's RSRP, recorded every 30 s when reliable,
  `~/field/gain_pairs_rsrp.csv`, median, 3 pairs needed). Cells and Targets show it as SDR dBm; when there is no
  fresh reliable RSRP (2G / 3G / 5G, or older than 2 min) the old channel-level figure is shown, marked *.
  Hover the value for where it came from, SINR and gain. **Not yet checked on the rig** - after a few minutes of
  decoding next to the modems the two figures should agree within a few dB at any gain.
- **Bands by hand (Modems page):** 4G band buttons on the Calyx and the Quectel, 5G band buttons on the Quectel
  (none lit = all). Saved in settings, given to the scans as `--lte-bands` / `--bands`, a running modem restarts.
  When following targets, the target bands are used on 5 passes and the hand-picked ones on every 6th.
- **Quectel 4G bands:** `AT+QNWPREFCFG="lte_band",<a:b:c>` is now set like the 5G list (from the plan or the
  buttons), with the original saved in `~/field/quectel_lte_band_orig.txt` and put back at exit. **Untested on
  the RG255C** - if its 4G sweep ignores the list, the scan still works, it just covers every band.
- **2G bands (probe run on the rig):** `modems/band_probe.py` found `AT^NETSCAN=0,2` = 2G 1800 only, and that the
  plain 2G scan `AT^NETSCAN=0` returned **only 900 MHz cells** (13, 116, 119) while `0,2` found 1800 cells (649,
  662) - so before this, 1800 MHz 2G cells were probably being missed. Every 2G scan is now the plain scan plus
  `0,2`; a 2G target scans only its band (512-885 = 1800). Band 4 gave ERROR after 60 s (maybe 900; not used).
  `AT^SYSCFGEX?` band mask 2000000400180 = EGSM 900 + DCS 1800 + WCDMA 2100 + WCDMA 900.
- Tests: `tests/modem_plan.py` 35 checks (Quectel 4G list set and put back, Calyx band jobs, the Modems page band
  save, RSRP preferred over channel level); `lte/rsrp.py` self-test (suite `rsrp`).

## 9s. Seven pages and a new top bar (18 Dec)
- Menu: **Targets** (opens first; Overview merged in), Cells, DF, Decode, Wi-Fi, **Rig** (tabs Rig check / Modems /
  System), Array (hidden), **Settings** (tabs Settings / Files / Manual scans). `dashboard/web/js/pages/combo.js`
  builds the tabbed pages from the old ones; old addresses are moved (`MOVED` in `shell.js`).
- Top bar: Targets heard, Modems, **Blade** (what holds the blade: idle / decoding / DF / Wi-Fi, stop button), **PC**
  (CPU %, one bar per thread, temperature, W), **Pi** (CPU %, temperature - the Pi agent now reports CPU %, so
  update the Pi). `live` gives `sys.per`, `blade` and `pi.cpu / pi.temp`.
- One blade = one job: DF it / Decode it (pop-up, Targets, Cells, Decode) ask "stop decoding and DF this?" when the
  blade is busy with the other (`bladeFor()` in `shell.js`); with 2+ blades it does not ask.
- **Target found: Ask / Auto decode / Auto DF** (top bar, `settings.auto.on_found`, `target_auto()` in
  `api/base.py`). Ask = pop-up and beep with DF it / Decode it. Auto decode = every matched cell of every target goes
  on the decode list (more are added as they are found). Auto DF = the first target found is DF'd; DF is never taken
  from a cell already being DF'd - later targets' pop-ups say "already DF'ing X - press DF it to switch". Neither
  takes the blade from the other job (auto DF waits while you decode, auto decode waits while you DF). A target's
  own auto ticks always count. Test: `tests/modem_plan.py` (44 checks).
- Later the same day: **Modems** is its own page again (Rig = Rig check + System). The top bar's core bars use class
  `tcores` (`.cores` is the System page's per-thread list - sharing it broke that list). **Clear** now clears for
  good (no "show cleared"): a row only comes back when it changes (a cell heard again). **Clear page** / **Clear
  all** in the top bar clear every table on the page / everywhere (+ decode alerts and visit log); targets, learned
  gains and pcaps are never bulk-cleared (`bulk: false`). `TABLES` / `Table.clear()` in `table.js`.
- **Band buttons fixed:** a click now shows at once and stays (the rig's answer is only taken once it agrees, or
  after 15 s); the save goes out ~1 s after the last click, so a running modem restarts once, not per click (the
  page used to repaint the old bands from the Pi before it had saved - buttons flipped back). Same for 2G/3G/4G.
- **2G bands on the Calyx:** 900 / 1800 buttons (`calyx_scan.py --gsm-bands 900 1800`; none = both).

## 9t. Power match test: gain sweep and offsets per gain step (18 Dec)
- **Power test** (Decode page tick, `power_test` in the decode watch settings): each 4G visit records at the
  levelled gain, then -12, -6, +6, +12 dB from it (one step per visit, full decode each time, no re-levelling -
  `args.hold_gain` in `lte/track.py`), and saves an SDR RSRP / modem RSRP pair every visit. Gains it uses are not
  remembered as good gains. Untick after.
- **Offsets per gain step** (`core/gain_learn.py`): the band model also keeps the offset per 10 dB gain step;
  `offset_for(m, gain)` uses the step's own once it has 3 pairs, else the band median - so a blade gain that is not
  exactly 1 dB per step is corrected. Used by SDR dBm and by the starting gain from modem power.
- **Report:** `python3 tools/power_match.py [--last 30] [--level]`: per band offset, spread, offset per gain step
  (flags "gain matters" above 2 dB), and how far SDR dBm lands from the modem's (median, 90%).
- Starting gain from modem power: `G.suggest()` (decode service and DF) - the cell's last good gain, else the
  carrier's, else from the modem's dBm via the channel-level model. Gain is levelled again before every decode,
  so moving is fine.

**Fix (18 Dec): Decode settings Save hung the dashboard.** `decode_action` held `_LOCK` and then called
`save_settings`, which takes the same lock, so with a plain `threading.Lock` the request never returned. Nothing was
saved (the power test box came back unticked), and every later decode, target or settings save hung until the
dashboard was restarted. `_LOCK` is now an `RLock`. The "restart the service" note now shows only when the gain or
the antennas actually change. Test: `tests/modem_plan.py` decode_save (52 checks).

**Per-cell offsets (18 Dec).** The first real power test (902 pairs, cells 347 / 3725 / 6300 / 6225) gave SDR vs
modem a median of 2.4 dB apart, with 90% within 6.1 dB. Within one cell the offset barely moved with the gain
(B1 flat across 30-50 dB, B20 6300 flat; B8 looked ~8 dB off, but that compared older readings against newer
ones). Two B20 cells sat ~6.6 dB apart at every gain, which is the cell (the modem and blade antennas see each
mast differently), not the gain. So `core/gain_learn.model()` now also keeps an offset per cell (`cells`,
"chan:id"), and `offset_for(m, gain, chan, cid)` uses a cell's own offset once it has `CELL_MIN_PAIRS` (10) pairs,
else the band's per gain step, else the band's median. `modem_scale(..., cid=)` returns `own`; the Cells page hover
says "pairs for this cell (its own offset)". `tools/power_match.py` lists the offsets per cell, gives the gain
verdict from each cell on its own (mixing cells no longer looks like "gain matters"), and shows the match with
band-only offsets next to the match with per-cell offsets. Tests: `tests/modem_plan.py` cell_offsets (55 checks).

**Heard NOW, pop-up batches (18 Dec).** Targets counted as "heard" for any matching cell still in the Cells data,
however old, so after Clear all, or with the modems stopped, targets still showed red "heard" and new targets
popped up for cells heard minutes earlier. Now `HEARD_NOW_S` (180 s, `api/base.py`) applies everywhere:
- a target is heard only if a matching cell was heard in the last 3 minutes; older shows "earlier" plus Last heard;
- pop-ups fire only for hearings in the last 3 minutes;
- the Targets pill and the "Cells matching any target now" table use the same 3 minutes;
- the Cells badge and the Modems pill count cells heard in the last 3 minutes, not every row ever seen.

Pop-ups show at most 3 cards; more fold into one "N more targets found" card (Open Targets / Dismiss these),
with one beep per batch. SDR dBm from the channel level (the fallback) is shown only while the decode service has
visited that cell in the last 2 minutes, so it is blank when the blade is idle.

**Modems share the work (18 Dec).** Before, a 4G target put BOTH modems on its band, so with 2G + 4G + 5G
targets the Calyx and the Quectel duplicated 4G. `modems/plan.py build(targets, calyxes=, quectel=)` now gives
2G/3G to the Calyx and 5G to the Quectel, and gives 4G to the side with less else to do (table in
`modems/README.md`). With only 4G targets both still look. With two Calyx their jobs are shared out
(`plan["calyx"]["slots"]`, `calyx_jobs(plan, npass, slot)`, `calyx_scan.py --plan-slot`); a spare Calyx takes 4G.
`dashboard/api/auto.py modems_in_use()` reads the roles (here or on the Pi). `covers(t, plan)` names the modem(s)
on the Targets page. Tests: `tests/modem_plan.py` (61 checks). The Pi needs updating (calyx_scan, plan).

**Add form: "+ add another" (18 Dec).** The shared cell form (`dashboard/web/js/shared.js cellForm / bindCellForm`;
Targets, Decode, DF) no longer has a hidden "add many at once" block with three empty rows. It shows one row,
then "+ add another" adds one row at a time (each with x). The button says "Add target" / "Decode it" / "DF it"
with one row, and "Add all targets" / "Decode all" / "DF the first heard" with more. After a successful add
(`spec` returns `ok`) the form clears back to one empty row, ready for the next. The Targets page has
"+ Add targets" at the top (opens the form). The JSON import stays. The modem output now says when a pass is the
usual full scan ("every 6th pass, so cells that are not targets are found too"), so a full scan while following
targets is not a surprise.

**Only the targets' bands (18 Dec).** The user wants a target to mean "scan only that cell's band", for speed.
`modems/plan.py FULL_EVERY` is now 0: while following targets the modems never do their usual full scan. The
Targets page has "Also a full scan: never / every 3rd / 6th / 10th pass" (`settings.auto.full_every`, default 0),
passed to `MP.build(full_every=)` by `plan_tick`. With no targets, the modems do their usual scans as before.

**Form drafts, Quectel band filter, version (18 Dec).**
- The add form's button reads "+ add row". What you type (all rows) is kept in this browser (`store` key
  `draft-<target|decode|df>`) when you change tab and come back; cleared after a successful add.
- The Quectel's AT+QSCAN sweep ignores the 4G band list: with a 4G band 20 target it still reported bands
  1/3/7/8/40/66 (sweep ~15 s either way). While following targets, `quectel_scan.keep_plan_bands()` now keeps
  only the plan's bands and kind (a blank band is worked out from the channel) and logs how many it left out.
  The Calyx really does limit 4G (`AT^NETSCAN=2,<band>`).
- Modems page: each card shows "Following the targets: X only" and dims its band buttons, which are only for
  when there are no targets.
- Top bar: `v <commit>` (`routes._version()`, git log once at start) shows which code is running. The user
  saw the old form after an update because the mini PC was a commit behind; this makes that visible.

**No copy targets, flag toggle, quieter pop-ups and log (18 Dec).**
- Each click of a cell's flag button used to add another copy of the same target (the user ended up with 4
  "Vodafone 4G 6300/21"). Every copy had a new id, so each one fired its own "target found" pop-up and beep.
- Targets that match on the same things (tech, channel, PCI/BSIC/PSC, Cell ID, TAC, operator) now count as one.
  `lists.read_targets()` drops copies, including ones already in an older targets.json. Adding one that is
  already there says "already a target".
- The flag button is a toggle (`targets` action `flag`): it is lit when the cell has its own target
  (`row.flagged`), and clicking it again removes that target. A wider target, such as a whole channel, is
  left alone. A cell you just flagged gets no "target found" pop-up (`TSEEN` is set when you flag it).
- Pop-ups: a second target on a cell that is already on screen adds no new card and no beep.
- Automatic actions log: "modems follow the targets" is noted only when what the modems scan changes, not
  each time the number of targets changes (`PLAN["said_txt"]`).
- Tests: `tests/modem_plan.py target_flags`.

**Decode wording, blade-hops table (18 Dec).**
- Decode status words shown in plain English (`ST_WORDS` in core.js, the service's word in the tooltip):
  synced = "signal, no ID yet" (2G sync heard, cell ID not read - usually weak), missing = "missed last visit".
- Decode page "Channels the blade hops" showed "1 of 5": its rows had a fixed clear-signature (`sig: () => 1`),
  so after Clear page / Clear all they never came back. Now `sig: r => r.visits`, so a channel reappears on
  its next visit.
- The "Every visit" log is emptied by its clear (and by Clear page), so it holds only visits since then.
- Targets page focus cards say "Modems - this target" / "Decode (SDR) - this target".

**Band + network entries (21 Dec).**
- A target can now be just a network and a band: `{"tech":"4G","band":20}`, `{"tech":"5G","band":"n28"}`,
  `{"tech":"2G","band":1800}` (2G is 900 or 1800). Typing `b20` / `band 20` / `n28` in the form's Channel box does
  the same. Accepted by the JSON import, the form and the API (`targets` action `replace` with a source, for
  Kestrel or any other program).
- The modems' plan scans those bands (`plan.target_band`, `_gsm_for`). Cells found fill the Cells page as usual.
- A band-only entry (`lists.is_scan`) never matches one cell, so there is no "target found" pop-up. The Targets
  table shows it as "scan · N cells" (cells heard in that band in the last 3 minutes), and it is not counted in
  the Targets badge. Band + operator (e.g. Vodafone 4G band 20) is a real target and matches only in that band.
- Tests: `tests/modem_plan.py band_scans`. No Pi change (the plan file has the same shape).

**One power number per cell, with a trend (23 Dec).** `dashboard/api/power.py`
- Cells and Targets show ONE "Power dBm": Calyx, Quectel and SDR (4G RSRP, learned offset taken off) averaged.
  Recent readings count most (20 s), one-off jumps are held to 6 dB, a quiet source fades out over 90 s.
- Arrow: green up = getting stronger, red down = getting weaker; none = steady or too few readings (needs 5 over
  25 s). The slope is taken within each source, so sources a few dB apart do not look like movement.
- The SDR is left out (a "!" after the number) while it is more than 10 dB from the modems: its offset needs
  learning again. After moving antennas / cables: `sudo mv ~/field/gain_pairs_rsrp.csv <other name>`, power test
  on for 10-15 minutes. On 23 Dec that took the gap from 7-14 dB to a median of 1.7 dB (90% within 3.4 dB).
- Each reading is in the hover, and Modem dBm / SDR dBm / SDR - modem dB are under "columns" (hidden now).
- `rsrp` in the API is still the modem's last single reading (starting gain and pop-ups use it); new fields:
  power, trend, trend_db_min, power_parts, power_note. Not yet tried while moving.
- Tests: `tests/modem_plan.py one_power`.

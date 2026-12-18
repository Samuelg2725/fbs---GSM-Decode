# modems/ - the cellular modems

Two Teltonika CALYX (ALA440) modems do 2G / 3G / 4G, the Quectel RG255C does 5G (and 4G). They find cells fast,
like a phone, without a SIM. On the rig they are plugged into the Pi (modem box) and run by `pi/agent.py`; the
dashboard's **Modems** page sets their roles and starts / stops them. These commands are for running them by hand.

| File | What it does |
|---|---|
| `calyx_scan.py` | Cell scan with a CALYX (`AT^NETSCAN`); `--pick` hands the strongest cell to the DF |
| `quectel_scan.py` | 5G (and 4G) cell scan with the Quectel (`AT+QSCAN`) |
| `lock.py` | Lock a CALYX onto exact cells / carriers and read the Cell ID it camps on |
| `timing.py` | How long a full modem scan takes per technology and band, and what it finds |
| `plan.py` | Modems follow the targets: works out what each modem scans from the target list (below) |
| `band_probe.py` | Tries the ways a 2G band might be written for `AT^NETSCAN` and reports which the Calyx accepts - run it on the Pi |
| `probe.py` | Find a modem's serial port and send it any AT command |
| `doctor.py` | Finds out why modems drop or hang (power, USB, ModemManager, ports) - run it on the Pi |
| `api.py` | The plain calls other programs should use (see `docs/LIBRARIES.md`) |

## Commands

| I want to… | Command |
|---|---|
| Find out why the modems drop (Pi) | `sudo python3 modems/doctor.py` (add `--fix` to apply the safe fixes) |
| 5G cells, sweep after sweep | `sudo python3 modems/quectel_scan.py --loop` (`--rat both` adds 4G) |
| 4G cells with a CALYX | `sudo python3 modems/calyx_scan.py` (`--band 20 3`, `--rat all` adds 2G) |
| Keep scanning and hand the strongest cell to the DF | `sudo python3 modems/calyx_scan.py --loop --pick` |
| Lock onto exact cells | `sudo python3 modems/lock.py --cells 6300:21 76:229` |
| Time a full scan of 2G and 4G | `sudo python3 modems/timing.py` |
| Send one AT command | `python3 modems/probe.py --cmd 'AT^CELLINFO=1'` |

ModemManager (Ubuntu's mobile-data service) talks to the modems and steals their replies. `setup/modem_ignore.sh`
tells it to leave them alone (`setup/pi.sh` runs it on the Pi).

### Reference scan with the Teltonika CALYX modem (ALA440)

The CALYX's modem decodes cells like a phone does. `modems/calyx_scan.py` makes it scan (`AT^NETSCAN`, no SIM needed)
and lists every cell it decoded: EARFCN, PCI, operator, TAC and Cell ID. Each cell is marked with whether the
SDR (`lte/decode.py` / `lte/track.py`, via `~/field/lte_cells.csv`) has decoded it with the same Cell ID.
At the end it prints the `lte/decode.py --cells ...` command for the cells the SDR has not decoded yet.

    sudo modprobe option && echo 1d12 0101 | sudo tee /sys/bus/usb-serial/drivers/option1/new_id   # once per boot
    sudo python3 modems/calyx_scan.py                 # LTE, all bands
    sudo python3 modems/calyx_scan.py --band 20 3     # only bands 20 and 3 (faster)
    sudo python3 modems/calyx_scan.py --rat all       # LTE + GSM
    sudo python3 modems/calyx_scan.py --sdr           # then the SDR decodes the same cells, and the two are compared
    sudo python3 modems/calyx_scan.py --loop --pick   # loop, and hand the strongest cell to df/blade.py --watch-target

`sudo python3 modems/lock.py --cells 6300:21 76:229` locks the modem to each exact cell (or `--earfcn` to a carrier)
and reads the Cell ID it camps on, to check the SDR's result (the modem is restarted at the end to undo the lock).

`modems/probe.py --cmd 'AT...'` sends any single AT command. Other useful ALA440 commands:
`AT^CELLINFO=1` (serving cell), `AT^CELLINFO=2` (neighbour cells with PCI and RSRP),
`AT^CELLLOCK=1,3,1,<earfcn>,<pci>` (lock onto one cell; set it in flight mode `AT+CFUN=0`, then `AT+CFUN=1`;
`AT^CELLLOCK=0` unlocks, which needs a modem restart to take effect).

#### Repeated passes (`--loop`): known cells get a quick check

Pass 1 decodes every cell fully (MIB, then SIB1 for the Cell ID). From pass 2 a cell already identified only gets
its MIB checked (still there, same PCI, same frequency offset) and is printed as `still on air` with its Cell ID.
SIB1 is decoded again every 10 minutes (`--full-every MINUTES`), and at once if the MIB check fails or the
frequency offset has jumped (a different transmitter on the same PCI). The time goes to the cells not yet decoded.
`--always-decode` keeps the old behaviour (full decode every pass, to measure how reliably each cell decodes).

#### Following the targets (`--plan`): `modems/plan.py`

The dashboard writes `~/field/modem_plan.json` from the target list (and sends it to the Pi when the modems run
there). `calyx_scan.py --plan FILE` and `quectel_scan.py --plan FILE` read it at the start of every pass, so a new
target changes what they scan without a restart:

| Target | Calyx (2G / 3G / 4G) | Quectel (4G / 5G) |
|---|---|---|
| 4G with a channel | only that channel's band (`AT^NETSCAN=2,<band>`) - quicker | 4G sweep, 4G band list set to the targets' bands |
| 4G, no channel | all of 4G | 4G sweep |
| 2G | 900 MHz channel: the plain 2G scan; 1800 MHz channel: `AT^NETSCAN=0,2`; no channel: both | its usual sweep |
| 3G | all of 3G | its usual sweep |
| 5G with a channel | its usual scan | 5G, band list set to the targets' bands |
| several | each of the above in turn, every pass | 4G + 5G together when both are needed |

**Sharing the work, so the modems do not scan the same thing.** 2G and 3G only a Calyx can do, 5G only the
Quectel. 4G (both can) goes to whichever has less else to do:

| Targets | Calyx | Quectel |
|---|---|---|
| only 4G | 4G bands | 4G bands (both look: quicker to spot) |
| 4G + 5G | 4G bands | 5G only |
| 2G / 3G + 4G | 2G / 3G only | 4G bands |
| 2G / 3G + 4G + 5G | 2G / 3G only (a second Calyx with nothing to do takes 4G) | 4G + 5G in one sweep |

With two Calyx in use (Calyx 1 and 2) the plan shares their jobs out, longest first, to the one with less to do;
each scan reads its own share (`--plan-slot calyx1` / `calyx2`, added by the dashboard). The dashboard tells the
plan which modems are in use (a role other than off), and the Targets page says which modem looks for each target.

With targets the modems scan ONLY what the targets need (no full scan; the Targets page can add one every 3rd / 6th /
10th pass if you want other cells too). A target with no technology does not
change the plan. The Quectel's 5G band list is changed only when the plan changes (then a 5 s pause - a sweep
straight after a band change has come back empty) and is put back to its usual list afterwards. The same goes
for its 4G list (`AT+QNWPREFCFG="lte_band"`, saved in `~/field/quectel_lte_band_orig.txt` until put back).

#### Picking bands by hand (Modems page)

Each modem card has **2G bands** (Calyx: 900 / 1800, `--gsm-bands`), **4G bands** (Calyx and Quectel) and **5G bands** (Quectel) buttons; none lit = every band.
They are used on the modem's own passes (the usual scan, every 6th pass when following targets):
`calyx_scan.py --lte-bands 20 3` scans 2G and 3G whole and 4G band by band; `quectel_scan.py --lte-bands 3:20
--bands 78` sets the Quectel's 4G and 5G lists. Changing them restarts a running modem.

2G bands: `modems/band_probe.py` (18 Dec, firmware ALA440_A.57.8) found `AT^NETSCAN=0,2` gives only 1800 MHz
cells, while the plain `AT^NETSCAN=0` gave only 900 MHz cells. So every 2G scan is now two scans: the plain one
(900) and `0,2` (1800, about 6 s). 1, 3, 8, MHz numbers and bit masks are refused; 4 gave ERROR after 60 s.
`sudo python3 modems/band_probe.py` (stop the Calyx scan first) runs the tries again; answers go to
`~/field/band_probe.txt`.

#### Full modem scan of 2G and 4G with timings: `modems/timing.py`

    sudo python3 modems/timing.py               # 2G, 4G band by band, then everything at once; no 3G scan

Each technology is scanned in full (all its bands in one command, which finds the most) and the whole set is
repeated, because each modem scan is a snapshot and weak cells come and go. Every cell found in any round is kept,
with how many rounds saw it and when it was first found; each scan is timed. `--per-band` adds the quick 4G
band-by-band scans. Results: ~/field/modem_timing.csv.

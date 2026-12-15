# pi/ - the modem box (Raspberry Pi 5)

The three modems plug into the Pi (through a powered USB hub). `pi/agent.py` runs them and serves what they hear
to the mini PC on port 8010; the dashboard pulls from it every ~2 s, so the Modems and Cells pages work the same as
if the modems were plugged into the mini PC. The modems stay off at boot until started from the dashboard.

| Command (on the Pi unless said) | What it does |
|---|---|
| `cd ~/fbs-upload && sudo sh setup/pi.sh` | One-time setup: name `fbs-pi`, address 10.1.0.52, clock from the mini PC, ModemManager off the modems, USB current, the agent service |
| `sh setup/update_pi.sh revector@10.1.0.52` | **On the mini PC**, after a `git pull`: copy the code to the Pi and restart the agent |
| `systemctl status fbs-pi-agent` | Is the agent running |
| `journalctl -u fbs-pi-agent -f` | The agent's log (modem output: `~/field/dashboard_logs/`) |
| `sudo python3 modems/doctor.py` | Why do the modems drop / hang |

The Pi has no git: `update_pi.sh` replaces its copy of the folder as a whole (`~/field` is not touched) and
re-installs the service from `setup/pi_service.sh`.

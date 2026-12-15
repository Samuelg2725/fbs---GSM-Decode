# setup/ - install and service scripts

| Script | Where | What it does |
|---|---|---|
| `ubuntu.sh` | mini PC, once | Installs everything: BladeRF library + FPGA images, GNU Radio + gr-gsm, srsRAN 4G with our patch, Python packages |
| `dashboard_service.sh` | mini PC | Makes the dashboard a service that starts at power-on (`fbs-dashboard`) |
| `timeserver.sh` | mini PC | The mini PC gives the time to the Pi (so modem and blade times match) |
| `fix_ip.sh` | mini PC / Pi | Fixed address that stays up with no DHCP server (10.1.0.51; `10.1.0.52` for the Pi) |
| `pi.sh` | Pi, once | Sets up the modem box (see `pi/README.md`) |
| `pi_service.sh` | Pi | Installs / restarts the modem agent service (`pi.sh` and `update_pi.sh` run it) |
| `update_pi.sh` | mini PC | Copies the code to the Pi and restarts its agent |
| `modem_ignore.sh` | Pi / mini PC | Tells ModemManager to leave the modems alone |

Run them from the repository folder, for example `cd ~/fbs-upload && sudo sh setup/dashboard_service.sh`
(`ubuntu.sh` with `bash`, without sudo: it asks when it needs it).

#!/bin/sh
# Tell ModemManager (Ubuntu's mobile-data service) to leave the rig's modems alone, permanently.
# ModemManager talks to Quectel modems on its own and steals their replies, so modems/quectel_scan.py sweeps come back
# empty. This udev rule marks the Quectel RG255C (EBD070, 2c7c:0316) and the Teltonika CALYX (1d12:0101) as
# "ignore", and the u-blox ZED-F9R GPS (1546:*); ModemManager keeps running for anything else. Run once:   sudo sh setup/modem_ignore.sh
# Undo:   sudo rm /etc/udev/rules.d/77-fbs-modem-ignore.rules && sudo udevadm control --reload && sudo systemctl restart ModemManager
set -e
RULES=/etc/udev/rules.d/77-fbs-modem-ignore.rules
cat > "$RULES" <<'RULE'
# FBS rig: keep ModemManager off these modems (the scan tools talk to them directly)
ATTRS{idVendor}=="2c7c", ATTRS{idProduct}=="0316", ENV{ID_MM_DEVICE_IGNORE}="1"
ATTRS{idVendor}=="1d12", ATTRS{idProduct}=="0101", ENV{ID_MM_DEVICE_IGNORE}="1"
# the ZED-F9R GPS (u-blox): ModemManager probing it with AT commands upsets its serial stream
ATTRS{idVendor}=="1546", ENV{ID_MM_DEVICE_IGNORE}="1"
RULE
udevadm control --reload
udevadm trigger --action=change --subsystem-match=tty --subsystem-match=usb
systemctl restart ModemManager 2>/dev/null || true
echo "wrote $RULES - ModemManager now ignores the Quectel and the CALYX modems and the u-blox GPS (also after reboots)."

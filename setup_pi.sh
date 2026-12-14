#!/bin/sh
# One-time setup of a Raspberry Pi 5 as the rig's MODEM BOX (both Calyx + the Quectel plug into it).
#
#   cd ~/fbs-upload && sudo sh setup_pi.sh                # Pi = 10.1.0.52, mini PC (time) = 10.1.0.51
#   sudo sh setup_pi.sh 10.1.0.52 10.1.0.51               # or give them
#
# What it does (safe to run again):
#   1. names the Pi "fbs-pi" (reachable as fbs-pi.local) and gives its ethernet the fixed address, keeping the
#      link up with no DHCP server (the same fix as the mini PC's SSH drop)
#   2. takes its clock from the mini PC (systemd-timesyncd), so modem times match the blade's
#   3. keeps ModemManager off the modems (setup_modem_ignore.sh)
#   4. lets the USB ports give the modems full current (Pi 5: usb_max_current_enable=1) - reboot needed
#   5. installs pi_agent.py as a service: starts at boot, restarts if it stops, runs the modems
# Then on the mini PC: Settings -> Modem box -> address fbs-pi.local (or the IP) -> Save + connect.
set -e
PI_IP="${1:-10.1.0.52}"
PC_IP="${2:-10.1.0.51}"
REPO="$(cd "$(dirname "$0")" && pwd)"
RUSER="${SUDO_USER:-$(logname 2>/dev/null || echo pi)}"
RHOME="$(getent passwd "$RUSER" | cut -d: -f6)"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
if ! grep -qs "Raspberry Pi" /proc/device-tree/model && [ "$FBS_FORCE_PI" != 1 ]; then
    echo "this is not a Raspberry Pi - setup_pi.sh is for the MODEM BOX only. On the mini PC run setup_timeserver.sh."
    exit 1
fi

echo "== 1/5 name and network (fbs-pi, $PI_IP)"
hostnamectl set-hostname fbs-pi || true
grep -q "fbs-pi" /etc/hosts || echo "127.0.1.1 fbs-pi" >> /etc/hosts
if command -v nmcli >/dev/null 2>&1; then
    CON="$(nmcli -t -f NAME,DEVICE con show | grep ':eth0$' | head -1 | cut -d: -f1)"
    [ -n "$CON" ] || { nmcli con add type ethernet ifname eth0 con-name fbs-eth0 >/dev/null; CON=fbs-eth0; }
    nmcli con mod "$CON" ipv4.method auto ipv4.addresses "$PI_IP/24" ipv4.dhcp-timeout infinity ipv4.may-fail yes \
        ipv4.link-local enabled ipv6.method link-local connection.autoconnect yes connection.autoconnect-retries 0
    nmcli con up "$CON" >/dev/null 2>&1 || true
    echo "   eth0 ($CON): $PI_IP/24 + DHCP when there is one + link-local"
else
    echo "   !! NetworkManager not found - give eth0 the address $PI_IP/24 by hand"
fi

echo "== 2/5 clock from the mini PC ($PC_IP)"
if command -v chronyd >/dev/null 2>&1; then
    D=/etc/chrony/conf.d; mkdir -p "$D"
    printf '# FBS modem box: time from the mini PC\nserver %s iburst prefer minpoll 4 maxpoll 6\n' "$PC_IP" > "$D/fbs.conf"
    grep -q "conf.d" /etc/chrony/chrony.conf || echo "confdir /etc/chrony/conf.d" >> /etc/chrony/chrony.conf
    systemctl restart chrony
    echo "   chrony: server $PC_IP"
fi
mkdir -p /etc/systemd/timesyncd.conf.d
printf '[Time]\nNTP=%s\nFallbackNTP=pool.ntp.org\nPollIntervalMinSec=32\n' "$PC_IP" > /etc/systemd/timesyncd.conf.d/fbs.conf
timedatectl set-ntp true 2>/dev/null || true
systemctl restart systemd-timesyncd 2>/dev/null || echo "   !! systemd-timesyncd not running - install chrony and point it at $PC_IP"

echo "== 3/5 ModemManager off the modems"
sh "$REPO/setup_modem_ignore.sh" || true

echo "== 4/5 full USB current for the modems"
CFG=/boot/firmware/config.txt; [ -f "$CFG" ] || CFG=/boot/config.txt
if [ -f "$CFG" ] && ! grep -q "^usb_max_current_enable=1" "$CFG"; then
    echo "usb_max_current_enable=1" >> "$CFG"; echo "   added usb_max_current_enable=1 to $CFG (reboot to apply)"
else
    echo "   already set (or no config.txt)"
fi
echo "   NOTE: three modems still need more than a Pi's ports give - use a POWERED USB hub for them"

echo "== 5/5 the modem agent service"
python3 -c "import numpy" 2>/dev/null || apt-get install -y python3-numpy python3-scipy || echo "   !! install python3-numpy when online"
mkdir -p "$RHOME/field"; chown "$RUSER": "$RHOME/field"
cat > /etc/systemd/system/fbs-pi-agent.service <<EOF
[Unit]
Description=FBS modem box agent (runs the modems, serves them to the mini PC)
After=network.target

[Service]
ExecStart=/usr/bin/python3 $REPO/pi_agent.py --field $RHOME/field
WorkingDirectory=$REPO
Environment=SUDO_USER=$RUSER
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=25

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now fbs-pi-agent
sleep 2
systemctl --no-pager --lines=5 status fbs-pi-agent || true
echo
echo "done. The agent listens on port 8010.  Logs: journalctl -u fbs-pi-agent -f   (modem output: ~/field/dashboard_logs)"
echo "On the mini PC: Settings -> Modem box -> fbs-pi.local (or $PI_IP) -> Save + connect.  Reboot the Pi once for the USB current."

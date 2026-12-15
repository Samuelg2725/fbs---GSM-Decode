#!/bin/sh
# Give this mini PC its fixed rig address (default 10.1.0.51/24) on the wired port, now and after every reboot,
# with no router / DHCP needed (internet sharing off). Keeps DHCP + link-local as extras when they exist.
#   sudo sh setup/fix_ip.sh                 # 10.1.0.51
#   sudo sh setup/fix_ip.sh 10.1.0.52       # the Pi
IP="${1:-10.1.0.51}"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
DEV="$(nmcli -t -f DEVICE,TYPE dev | awk -F: '$2=="ethernet"{print $1; exit}')"
[ -n "$DEV" ] || { echo "no wired port found (nmcli dev)"; exit 1; }
ip addr add "$IP/24" dev "$DEV" 2>/dev/null || true          # right now, no reconnect (SSH stays up)
CON="$(nmcli -t -f NAME,DEVICE con show | awk -F: -v d="$DEV" '$2==d{print $1; exit}')"
[ -n "$CON" ] || CON="$(nmcli -t -f NAME,TYPE con show | awk -F: '$2=="802-3-ethernet"{print $1; exit}')"
if [ -n "$CON" ]; then
    nmcli con mod "$CON" ipv4.method auto ipv4.addresses "$IP/24" ipv4.dhcp-timeout infinity ipv4.may-fail yes \
        ipv4.link-local enabled connection.autoconnect yes connection.autoconnect-retries 0
    echo "saved $IP/24 on $DEV ($CON) - stays after reboots"
else
    echo "no saved connection for $DEV - the address is set until the next reboot only"
fi
ip -4 -o addr show dev "$DEV" | awk '{print "  " $4}'

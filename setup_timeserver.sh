#!/bin/sh
# Make the mini PC the rig's clock for the modem box (Pi), also with no internet in the field.
#   cd ~/fbs-upload && sudo sh setup_timeserver.sh
# Uses chrony (Ubuntu's time service): serves time to the 10.1.0.x and link-local networks and keeps serving
# from its own clock when it has no internet ("local stratum"). Safe to run again.
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
if [ -f /etc/systemd/system/fbs-pi-agent.service ]; then
    echo "this is the modem box (Pi) - run setup_timeserver.sh on the MINI PC. (The Pi takes its time from it.)"; exit 1
fi
if ! command -v chronyd >/dev/null 2>&1; then
    apt-get install -y chrony || { echo "!! chrony is not installed and could not be installed (needs internet once)"; exit 1; }
fi
D=/etc/chrony/conf.d; [ -d "$D" ] || D=/etc/chrony
cat > "$D/fbs.conf" <<'EOF'
# FBS rig: the modem box (Pi) takes its time from here
allow 10.1.0.0/24
allow 169.254.0.0/16
allow 192.168.0.0/16
local stratum 8
EOF
if [ "$D" = /etc/chrony ] && ! grep -q "fbs.conf" /etc/chrony/chrony.conf; then
    echo "include /etc/chrony/fbs.conf" >> /etc/chrony/chrony.conf
fi
systemctl restart chrony 2>/dev/null || systemctl restart chronyd
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw allow 123/udp >/dev/null && echo "firewall: allowed time requests (udp 123)"
fi
echo "the mini PC now serves time to the modem box."
chronyc tracking 2>/dev/null | head -4 || true

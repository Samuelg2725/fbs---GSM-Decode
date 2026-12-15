#!/bin/sh
# Install (or re-install) the modem agent as a service on the Pi and (re)start it. setup/pi.sh and
# setup/update_pi.sh run this for you; by hand:   cd ~/fbs-upload && sudo sh setup/pi_service.sh
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUSER="${SUDO_USER:-$(logname 2>/dev/null || echo pi)}"
RHOME="$(getent passwd "$RUSER" | cut -d: -f6)"
mkdir -p "$RHOME/field"; chown "$RUSER": "$RHOME/field"
cat > /etc/systemd/system/fbs-pi-agent.service <<UNIT
[Unit]
Description=FBS modem box agent (runs the modems, serves them to the mini PC)
After=network.target

[Service]
ExecStart=/usr/bin/python3 $REPO/pi/agent.py --field $RHOME/field
WorkingDirectory=$REPO
Environment=SUDO_USER=$RUSER
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=25

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable fbs-pi-agent >/dev/null 2>&1
systemctl restart fbs-pi-agent
sleep 2
systemctl --no-pager --lines=5 status fbs-pi-agent | head -8 || true

#!/bin/sh
# Make the dashboard start by itself when the MINI PC powers on, and restart by itself if it ever stops.
#   cd ~/fbs-upload && sudo sh setup/dashboard_service.sh
# After this: never run "sudo python3 dashboard/server.py" by hand again (it would say port 8000 is taken).
#   status:   systemctl status fbs-dashboard          restart (after a git pull):  sudo systemctl restart fbs-dashboard
#   its log:  journalctl -u fbs-dashboard -f          stop it for good:            sudo systemctl disable --now fbs-dashboard
set -e
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
if grep -qs "Raspberry Pi" /proc/device-tree/model; then
    echo "this is the Pi - the dashboard runs on the MINI PC"; exit 1
fi
REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUSER="${SUDO_USER:-$(logname 2>/dev/null || echo revector)}"
RHOME="$(getent passwd "$RUSER" | cut -d: -f6)"
cat > /etc/systemd/system/fbs-dashboard.service <<UNIT
[Unit]
Description=FBS rig dashboard (port 8000)
After=network.target

[Service]
ExecStart=/usr/bin/python3 $REPO/dashboard/server.py --field $RHOME/field
WorkingDirectory=$REPO
Environment=SUDO_USER=$RUSER
Environment=LD_LIBRARY_PATH=/usr/local/lib
Restart=always
RestartSec=3
KillSignal=SIGTERM
TimeoutStopSec=25

[Install]
WantedBy=multi-user.target
UNIT
fuser -k 8000/tcp 2>/dev/null || true          # a dashboard started by hand: stop it, the service takes over
sleep 1
systemctl daemon-reload
systemctl enable fbs-dashboard >/dev/null 2>&1
systemctl restart fbs-dashboard
sleep 3
systemctl --no-pager --lines=4 status fbs-dashboard | head -12 || true
# the name link (http://<name>.local:8000) works whatever addresses there are - needs avahi (Bonjour for Linux)
if ! systemctl is-active --quiet avahi-daemon; then
    apt-get install -y avahi-daemon >/dev/null 2>&1 || echo "   !! could not install avahi-daemon (needs internet once)"
    systemctl enable --now avahi-daemon >/dev/null 2>&1 || true
fi
echo
echo "done - the dashboard now starts at power-on. Open it on the Mac at (the same link every time):"
echo "   http://$(hostname).local:8000"
echo "or by address:"
ip -4 -o addr show | awk '$2!="lo"{split($4,a,"/"); print "   http://" a[1] ":8000"}'

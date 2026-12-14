#!/bin/sh
# Copy this folder's code to the modem box (Pi) and restart its agent. Run on the MINI PC after a git pull:
#   cd ~/fbs-upload && sh update_pi.sh                 # Pi = revector@fbs-pi.local
#   sh update_pi.sh pi@10.1.0.52                       # or give user@host
# Skips .git and __pycache__ (the Pi's own cache files belong to root and cannot be overwritten). Asks for the
# Pi's password (and its sudo password for the restart).
set -e
DEST="${1:-revector@fbs-pi.local}"
cd "$(dirname "$0")/.."
NAME="$(basename "$(cd "$OLDPWD" && pwd)")"
tar -cf - --exclude=.git --exclude=__pycache__ --exclude='*.pyc' "$NAME" | ssh "$DEST" "tar -C ~ -xf -"
echo "copied $NAME to $DEST - restarting the modem agent there..."
ssh -t "$DEST" "sudo systemctl restart fbs-pi-agent && systemctl --no-pager --lines=0 status fbs-pi-agent | head -3"

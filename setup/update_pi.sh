#!/bin/sh
# Copy this folder's code to the modem box (Pi) and restart its agent. Run on the MINI PC after a git pull:
#   cd ~/fbs-upload && sh setup/update_pi.sh                  # Pi = revector@fbs-pi.local
#   sh setup/update_pi.sh revector@10.1.0.52                  # or give user@host
# The Pi's copy is replaced as a whole (files that moved or were deleted go too; ~/field is not touched), then
# the agent service is re-installed from setup/pi_service.sh and restarted. Asks for the Pi's password, then its
# sudo password.
set -e
DEST="${1:-revector@fbs-pi.local}"
REPO="$(cd "$(dirname "$0")/.." && pwd)"
NAME="$(basename "$REPO")"
[ -n "$NAME" ] || { echo "cannot tell this folder's name"; exit 1; }
cd "$REPO/.."
tar -cf - --exclude=.git --exclude=__pycache__ --exclude='*.pyc' "$NAME" \
    | ssh "$DEST" "rm -rf ~/.fbs-new && mkdir -p ~/.fbs-new && tar -C ~/.fbs-new -xf -"
echo "copied $NAME to $DEST - swapping it in and restarting the modem agent there..."
ssh -t "$DEST" "set -e; H=\$HOME; sudo rm -rf \"\$H/$NAME\"; mv \"\$H/.fbs-new/$NAME\" \"\$H/$NAME\"; \
rmdir \"\$H/.fbs-new\"; cd \"\$H/$NAME\" && sudo sh setup/pi_service.sh"

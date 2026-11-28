#!/bin/bash
# Install or upgrade the Kenwood CD Changer Manager on a Raspberry Pi. Run with sudo.
#
# Turnkey: after this runs the box needs nothing else. It finds the changer on
# any USB-serial adapter by itself, and if it has no WiFi to join it raises its
# own "Kenwood-Setup" network so the owner can point it at theirs from a phone.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
HOSTNAME_WANTED="${KENWOOD_HOSTNAME:-kenwood}"

echo "Installing packages..."
apt-get update -qq || true
DEBIAN_FRONTEND=noninteractive apt-get install -y \
    python3-flask python3-serial avahi-daemon network-manager >/dev/null

echo "Deploying app to /opt/kenwood ..."
install -d /opt/kenwood/templates
for f in app.py kenwood.py musicbrainz.py netsetup.py art.py; do
  if [ -f "$HERE/$f" ]; then
    install -m 644 "$HERE/$f" /opt/kenwood/
  else
    echo "  (keeping existing /opt/kenwood/$f - not in this bundle)"
    [ -f "/opt/kenwood/$f" ] || { echo "ERROR: $f is missing here and on the box"; exit 1; }
  fi
done
[ -f "$HERE/templates/index.html" ] && install -m 644 "$HERE"/templates/index.html /opt/kenwood/templates/
install -m 644 "$HERE"/kenwood-web.service /etc/systemd/system/kenwood-web.service

# Reachable as http://kenwood.local/ on any network it joins.
if [ "$(hostname)" != "$HOSTNAME_WANTED" ]; then
  echo "Setting hostname to $HOSTNAME_WANTED ..."
  hostnamectl set-hostname "$HOSTNAME_WANTED" || true
  sed -i "s/127\.0\.1\.1.*/127.0.1.1\t$HOSTNAME_WANTED/" /etc/hosts || true
fi

systemctl enable --now NetworkManager >/dev/null 2>&1 || true
systemctl enable --now avahi-daemon   >/dev/null 2>&1 || true
systemctl daemon-reload
systemctl enable kenwood-web.service
systemctl restart kenwood-web.service

echo
echo "Done. Open http://$HOSTNAME_WANTED.local/"
echo "If the Pi has no WiFi yet it will put up the 'Kenwood-Setup' network"
echo "(password kenwood425) - join that and open http://10.42.0.1/"

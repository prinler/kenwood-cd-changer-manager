#!/bin/bash
# factory-reset.sh - make this Pi into a clean master image.
#
# Run this ONCE, on the box you want to clone, immediately before powering down
# and imaging the SD card. It strips everything personal so the image can be
# handed to a stranger:
#
#   * the disc catalog (their shelf, not yours)
#   * saved WiFi networks and passwords
#   * SSH host keys and authorized_keys  <-- including remote access to this box
#   * shell history, logs, the first-run marker
#
# It is deliberately one-way. You will lose SSH access to this Pi. Pass --yes-wipe
# to prove you meant it.
set -e

if [ "$1" != "--yes-wipe" ]; then
  cat <<'MSG'
This erases the catalog, every saved WiFi password, and the SSH keys that let
you reach this box remotely. It is meant only for preparing a master image.

  sudo ./factory-reset.sh --yes-wipe

MSG
  exit 1
fi
[ "$(id -u)" = "0" ] || { echo "Run with sudo."; exit 1; }

echo "Stopping the app..."
systemctl stop kenwood-web || true

echo "Clearing the disc catalog..."
rm -f /opt/kenwood/catalog.db

echo "Forgetting saved WiFi networks..."
nmcli -t -f NAME,TYPE connection show 2>/dev/null \
  | awk -F: '$2=="802-11-wireless" || $2=="wifi" {print $1}' \
  | while read -r n; do echo "  - $n"; nmcli connection delete "$n" >/dev/null 2>&1 || true; done
# netplan can regenerate a baked-in profile at boot, so take its source out too
rm -f /etc/netplan/*wlan*.yaml /etc/netplan/50-cloud-init.yaml 2>/dev/null || true
rm -f /etc/wpa_supplicant/wpa_supplicant*.conf 2>/dev/null || true

echo "Removing SSH keys (host keys regenerate on first boot)..."
rm -f /etc/ssh/ssh_host_*
rm -f /home/*/.ssh/authorized_keys /root/.ssh/authorized_keys 2>/dev/null || true
cat > /etc/systemd/system/regen-ssh-host-keys.service <<'UNIT'
[Unit]
Description=Regenerate SSH host keys on first boot
ConditionPathExistsGlob=!/etc/ssh/ssh_host_*_key
Before=ssh.service
[Service]
Type=oneshot
ExecStart=/usr/bin/ssh-keygen -A
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
UNIT
systemctl enable regen-ssh-host-keys.service >/dev/null 2>&1 || true

echo "Clearing history and logs..."
rm -f /home/*/.bash_history /root/.bash_history 2>/dev/null || true
journalctl --rotate >/dev/null 2>&1 || true
journalctl --vacuum-time=1s >/dev/null 2>&1 || true
rm -rf /opt/kenwood/__pycache__ /tmp/ksrc 2>/dev/null || true
rm -rf /opt/kenwood.bak.* 2>/dev/null || true

echo "Resetting hostname to 'kenwood'..."
hostnamectl set-hostname kenwood || true
sed -i "s/127\.0\.1\.1.*/127.0.1.1\tkenwood/" /etc/hosts || true

sync
cat <<'MSG'

Done. This box is now a clean master.

Power it down (sudo poweroff), pull the SD card, and image it. On first boot the
clone will have no WiFi, so it raises the "Kenwood-Setup" network and waits to be
told where to connect.
MSG

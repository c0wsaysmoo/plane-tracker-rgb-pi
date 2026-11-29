#!/usr/bin/env bash
# install_wifi_setup.sh — install the first-boot WiFi setup hotspot (wifi_setup.py).
# If the Pi can't join a saved network within ~90s of booting, it broadcasts an
# open "PlaneTracker-Setup" network with a page for picking the home WiFi.
# Needs NetworkManager (Raspberry Pi OS Bookworm or newer). Idempotent.
#
# Usage:  sudo bash install_wifi_setup.sh ["Hotspot Name"] [hotspot-password]
#         (no password = open hotspot, easiest for whoever is setting it up)
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
  echo "Please run with sudo:  sudo bash $0" >&2
  exit 1
fi
if ! command -v nmcli >/dev/null; then
  echo "NetworkManager (nmcli) not found — this needs Raspberry Pi OS Bookworm or newer." >&2
  exit 1
fi

DIR=$(cd "$(dirname "$0")" && pwd)
AP_SSID=${1:-PlaneTracker-Setup}
AP_PASSWORD=${2:-}
if [[ -n "$AP_PASSWORD" && ${#AP_PASSWORD} -lt 8 ]]; then
  echo "Hotspot password must be at least 8 characters (or leave it out for an open hotspot)." >&2
  exit 1
fi

echo "==> 1/3  packages: dnsmasq-base (hands out addresses on the hotspot),"
echo "         python3-qrcode (the join-this-WiFi QR on the LED matrix)"
for pkg in dnsmasq-base python3-qrcode; do
  dpkg -s "$pkg" >/dev/null 2>&1 || apt-get install -y "$pkg" >/dev/null
done

echo "==> 2/3  captive-portal DNS (only applies while the hotspot is up)"
mkdir -p /etc/NetworkManager/dnsmasq-shared.d
cat >/etc/NetworkManager/dnsmasq-shared.d/wifi-setup-portal.conf <<'CFG'
# Answer every DNS lookup on the setup hotspot with the Pi's own address, so
# phones' connectivity checks land on the setup page and it pops up by itself.
address=/#/10.42.0.1
CFG

echo "==> 3/3  wifi-setup.service"
cat >/etc/systemd/system/wifi-setup.service <<UNIT
[Unit]
Description=WiFi setup hotspot when no saved network is reachable
After=NetworkManager.service
Wants=NetworkManager.service

[Service]
Type=simple
Environment="WIFI_SETUP_SSID=$AP_SSID"
Environment="WIFI_SETUP_PASSWORD=$AP_PASSWORD"
ExecStart=/usr/bin/python3 $DIR/wifi_setup.py
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT
chmod 600 /etc/systemd/system/wifi-setup.service   # may hold the hotspot password
systemctl daemon-reload
systemctl enable wifi-setup.service

if ! systemctl is-active --quiet NetworkManager; then
  echo
  echo "!! NetworkManager is installed but not running (this Pi still uses dhcpcd),"
  echo "   so the setup hotspot stays off until you switch:"
  echo "   sudo raspi-config -> Advanced Options -> Network Config -> NetworkManager"
fi

echo
echo "== Done. The hotspot \"$AP_SSID\" will appear on any boot where no saved WiFi"
echo "   connects within ~90s. Setup page: http://10.42.0.1 (usually pops up by itself)."
echo "   Logs:  journalctl -u wifi-setup -b"

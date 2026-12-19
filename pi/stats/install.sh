#!/bin/bash
# Installs pi-stats: a tiny read-only web service on port 8098 that answers only LAN addresses
# and reports the Pi's health to the dashboard. Bookworm or Trixie. Safe to run again.
#   sudo bash pi/stats/install.sh
set -e
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
python3 -m py_compile pi-stats.py
install -d -m 755 /usr/local/lib/pi-stats
install -m 755 pi-stats.py /usr/local/lib/pi-stats/pi-stats.py
# a fixed system user (DynamicUser could not query systemd over D-Bus on Pi OS)
id pistats >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin pistats
usermod -aG video pistats
cat > /etc/systemd/system/pi-stats.service <<'UNIT'
[Unit]
Description=LinBPQ Pi health stats for the dashboard (read-only, LAN only)
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 /usr/local/lib/pi-stats/pi-stats.py
Environment=PORT=8098
User=pistats
Group=pistats
SupplementaryGroups=video
ProtectSystem=strict
ProtectHome=yes
NoNewPrivileges=yes
PrivateTmp=yes
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable pi-stats >/dev/null 2>&1
systemctl restart pi-stats
sleep 3
echo "== what the dashboard will see:"
curl -s http://127.0.0.1:8098/stats; echo

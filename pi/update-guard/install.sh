#!/bin/sh
# Installs bpq-guard (apt pre-upgrade snapshot + post-upgrade check + restore) and bpq-update.
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
set -e
if [ ! -f /etc/bpq32.cfg ]; then
  echo "This doesn't look like a LinBPQ Pi (no /etc/bpq32.cfg). Nothing installed."; exit 1; fi
D=$(dirname "$0")
install -m 755 "$D/bpq-guard"  /usr/local/sbin/bpq-guard
install -m 755 "$D/bpq-update" /usr/local/sbin/bpq-update
install -m 644 "$D/80bpq-guard" /etc/apt/apt.conf.d/80bpq-guard
mkdir -p /var/lib/bpq-guard
echo "Installed. Taking a first snapshot (node stops for a few seconds)..."
/usr/local/sbin/bpq-guard snapshot install
/usr/local/sbin/bpq-guard check

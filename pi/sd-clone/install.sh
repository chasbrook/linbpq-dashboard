#!/bin/bash
# Installs bpq-sdclone (SD card clone to a USB card reader) and updates pi-control, which tells the dashboard about the reader, then lists the disks.
set -e
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
command -v rsync >/dev/null && command -v sfdisk >/dev/null && command -v mkfs.vfat >/dev/null \
  || DEBIAN_FRONTEND=noninteractive apt-get install -y -q rsync fdisk dosfstools >/dev/null
bash -n bpq-sdclone
install -m 755 bpq-sdclone /usr/local/sbin/bpq-sdclone
bash ../control/install.sh | grep -E '^pi-control:|^Port 8099'
echo "pi-control version: $(grep -m1 '^VERSION' /usr/local/lib/pi-control/pi-control.py)"
echo
/usr/local/sbin/bpq-sdclone --list
echo
echo "Next: sudo bpq-sdclone --init /dev/sdX   (sdX = the line marked 'candidate'; it asks you to type ERASE)"

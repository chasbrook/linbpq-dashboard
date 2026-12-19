#!/bin/bash
# Nightly 7-day rolling backup of LinBPQ to a USB stick mounted at /mnt/usbbackup.
# Mount the stick first (for example a FAT32 stick labelled BPQBACKUP, in /etc/fstab:
#   LABEL=BPQBACKUP /mnt/usbbackup vfat defaults,nofail,uid=0,gid=0,umask=022 0 0 )
#   sudo bash pi/backup/install.sh
set -e
cd "$(dirname "$0")"
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
install -m 755 bpq-backup.sh /usr/local/sbin/bpq-backup.sh
echo "0 3 * * * root /usr/local/sbin/bpq-backup.sh >/dev/null 2>&1" > /etc/cron.d/bpq-backup
echo "Installed; runs at 03:00. Test now with: sudo /usr/local/sbin/bpq-backup.sh"

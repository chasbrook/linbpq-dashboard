#!/bin/bash
# LinBPQ nightly backup to the USB stick: 7-day rolling bpq-<Weekday>.tgz plus bpq32-latest.cfg.
# Stops LinBPQ for the few seconds tar takes. Logs to the journal: journalctl -t bpq-backup
set -u
DEST=/mnt/usbbackup
UNIT=linbpq
log() { logger -t bpq-backup "$*"; echo "$*"; }
mountpoint -q "$DEST" || { log "ERROR: $DEST is not mounted, no backup taken"; exit 1; }
DAY=$(LC_ALL=C date +%a)
OUT="$DEST/bpq-$DAY.tgz"; TMP="$DEST/.bpq-$DAY.tgz.part"
PATHS="etc/bpq32.cfg opt/oarc/bpq etc/apt/sources.list.d"
[ -d /etc/NetworkManager/conf.d ] && PATHS="$PATHS etc/NetworkManager/conf.d"
running=0
systemctl is-active -q "$UNIT" && running=1
trap '[ "$running" = 1 ] && systemctl start "$UNIT"' EXIT
[ "$running" = 1 ] && systemctl stop "$UNIT"
tar -C / -czf "$TMP" $PATHS 2>/run/bpq-backup.err
rc=$?
[ "$running" = 1 ] && systemctl start "$UNIT"
running=0
if [ "$rc" -le 1 ]; then
  mv -f "$TMP" "$OUT" && cp -f /etc/bpq32.cfg "$DEST/bpq32-latest.cfg" && sync
  log "OK $OUT $(du -h "$OUT" | cut -f1)"
else
  rm -f "$TMP"
  log "ERROR: tar exit $rc: $(tail -n 3 /run/bpq-backup.err | tr '\n' ' ')"
  exit 1
fi

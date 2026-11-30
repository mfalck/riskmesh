#!/bin/sh
# Database backups for docker-compose.yml.
#   backup.sh               a backup every day; after a failed one, a new attempt every hour
#   backup.sh once          one backup; the exit status says whether it succeeded
#   backup.sh check [FILE]  restores a backup (default: the newest) into a temporary database and removes it again
#
# A backup only gets its final name once pg_dump has succeeded and the file is complete. Old backups
# are only deleted after a new one has succeeded, and the newest KEEP_MIN complete ones are always kept.
set -u
umask 077  # backups contain password hashes

BACKUP_DIR=${BACKUP_DIR:-/backups}
KEEP_DAYS=${KEEP_DAYS:-30}
KEEP_MIN=${KEEP_MIN:-7}
PG_DUMP=${PG_DUMP:-pg_dump}
CHECK_DB=riskmesh_restore_check

for n in "$KEEP_DAYS" "$KEEP_MIN"; do
  case $n in ''|*[!0-9]*) echo "KEEP_DAYS and KEEP_MIN must be whole numbers" >&2; exit 2 ;; esac
done
[ "$KEEP_MIN" -ge 1 ] || KEEP_MIN=1

complete() {  # the file can be unpacked and ends as a finished dump does
  gzip -t "$1" 2>/dev/null &&
    gzip -dc "$1" 2>/dev/null | tail -n 20 | grep -q '^-- PostgreSQL database dump complete'
}

newest_first() {  # names are dates, so sorting by name is sorting by age
  find "$BACKUP_DIR" -maxdepth 1 -type f -name 'riskmesh-*.sql.gz' | sort -r
}

delete_old() {
  kept=0
  newest_first | while IFS= read -r f; do
    if [ "$kept" -lt "$KEEP_MIN" ]; then
      if complete "$f"; then kept=$((kept + 1)); fi
    else
      find "$f" -mtime +"$KEEP_DAYS" -exec rm -f {} \;
    fi
  done
}

backup() {
  name=$BACKUP_DIR/riskmesh-$(date +%Y-%m-%d_%H%M%S).sql.gz
  part=$name.partial
  rm -f "$BACKUP_DIR"/riskmesh-*.partial
  # pg_dump compresses the file itself: in a pipe to gzip its exit status would be lost
  if "$PG_DUMP" -h db -U riskmesh -Z 6 -f "$part" riskmesh && complete "$part" && mv "$part" "$name"; then
    touch "$BACKUP_DIR/.last-success"  # read by the health check
    echo "backup made: $name"
    delete_old
    return 0
  fi
  rm -f "$part"
  echo "BACKUP FAILED: nothing was saved, and no old backups were deleted" >&2
  return 1
}

check() {
  file=${1:-$(newest_first | head -n 1)}
  if [ -z "$file" ] || ! complete "$file"; then
    echo "CHECK FAILED: no complete backup: ${file:-none found}" >&2
    return 1
  fi
  dropdb -h db -U riskmesh --if-exists "$CHECK_DB" && createdb -h db -U riskmesh "$CHECK_DB" || return 1
  gzip -dc "$file" | psql -h db -U riskmesh -d "$CHECK_DB" -q -v ON_ERROR_STOP=1 --single-transaction >/dev/null
  status=$?
  if [ "$status" -eq 0 ]; then
    tables=$(psql -h db -U riskmesh -d "$CHECK_DB" -At \
      -c "select count(*) from information_schema.tables where table_schema = 'public'")
    if [ "${tables:-0}" -ge 1 ]; then echo "restored $file: $tables tables"; else status=1; fi
  fi
  dropdb -h db -U riskmesh "$CHECK_DB"
  [ "$status" -eq 0 ] || echo "CHECK FAILED: $file could not be restored" >&2
  return "$status"
}

case ${1:-daily} in
  once) backup ;;
  check) check "${2:-}" ;;
  daily)
    while true; do
      if backup; then sleep 86400; else sleep 3600; fi
    done ;;
  *) echo "usage: backup.sh [once | check [FILE]]" >&2; exit 2 ;;
esac

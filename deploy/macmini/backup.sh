#!/bin/bash
# Nightly backup of the map database to the NAS (com.getride.getmap-backup.plist, 03:30).
#
# - Mounts the NAS share first if it isn't (BACKUP_SMB_URL, password from the keychain).
# - Refuses to write to the Mac's own disk when the share is missing.
# - Leaves out the raw answers (kept 7 days, the bulkiest part).
# - Checks the dump can be read back before it counts as a backup.
# - Copies getmap.env (the keys) next to the dumps, so a restore has them too.
# - Keeps the newest $BACKUP_KEEP dumps.
# - Writes backup-status.json, which get.map's /health and the viewer's Storage tab show.
set -euo pipefail
HOME_DIR="${GETMAP_HOME:-$HOME/getmap}"
set -a
# shellcheck disable=SC1091
source "$HOME_DIR/getmap.env"
set +a
PG_BIN="$(brew --prefix postgresql@17)/bin"
STATUS="${BACKUP_STATUS_FILE:-$HOME_DIR/backup-status.json}"
BACKUP_KEEP="${BACKUP_KEEP:-7}"

status() {   # status ok|failed "message" [file] [bytes]
  local tmp="$STATUS.tmp"
  printf '{"result":"%s","at":"%s","message":"%s","file":"%s","bytes":%s,"dir":"%s"}\n' \
    "$1" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "${2//\"/\'}" "${3:-}" "${4:-0}" "$BACKUP_DIR" > "$tmp"
  mv "$tmp" "$STATUS"
}
fail() { echo "$(date) backup FAILED: $1" >&2; status failed "$1"; exit 1; }
trap 'fail "stopped at line $LINENO"' ERR

# The share is mounted when its folder is on a different filesystem from /.
on_share() { [ -d "$1" ] && [ "$(df -P "$1" | awk 'NR==2{print $1}')" != "$(df -P / | awk 'NR==2{print $1}')" ]; }

share_root="$(dirname "$BACKUP_DIR")"
if ! on_share "$share_root" && [ -n "${BACKUP_SMB_URL:-}" ]; then
  echo "$(date) mounting $BACKUP_SMB_URL"
  osascript -e "mount volume \"$BACKUP_SMB_URL\"" >/dev/null 2>&1 || true
  for _ in $(seq 1 15); do on_share "$share_root" && break; sleep 2; done
fi
on_share "$share_root" || fail "the NAS share $share_root is not mounted (Finder › Go › Connect to Server)"
mkdir -p "$BACKUP_DIR"

stamp=$(date +%Y%m%d-%H%M)
file="getmap-$stamp.dump"
tmp="$BACKUP_DIR/$file.partial"
"$PG_BIN/pg_dump" --format=custom --compress=zstd:3 \
  --exclude-table-data='map.raw_responses*' \
  --file="$tmp" "$DATABASE_URL"
"$PG_BIN/pg_restore" --list "$tmp" > /dev/null || { rm -f "$tmp"; fail "the dump could not be read back"; }
mv "$tmp" "$BACKUP_DIR/$file"

# The settings and keys, readable by this user only.
install -m 600 "$HOME_DIR/getmap.env" "$BACKUP_DIR/getmap.env.backup"

# Keep the newest $BACKUP_KEEP dumps, and drop leftovers of runs that were cut short.
# shellcheck disable=SC2012
ls -1t "$BACKUP_DIR"/getmap-*.dump | tail -n +$(( BACKUP_KEEP + 1 )) | while read -r old; do rm -f "$old"; done
find "$BACKUP_DIR" -maxdepth 1 -name 'getmap-*.dump.partial' -mtime +1 -delete

bytes=$(stat -f %z "$BACKUP_DIR/$file" 2>/dev/null || stat -c %s "$BACKUP_DIR/$file")
status ok "backup ok" "$file" "$bytes"
echo "$(date) backup ok: $file ($(du -h "$BACKUP_DIR/$file" | cut -f1))"

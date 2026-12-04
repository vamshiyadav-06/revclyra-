#!/usr/bin/env bash
# Verified database + uploaded-documents backup of the production stack.
#   scripts/production/backup.sh
# Settings (environment): BACKUP_DIR (default /opt/clyptus/backups), BACKUP_KEEP_DAYS (default 14),
# BACKUP_ENCRYPTION_KEY_FILE (required; outside BACKUP_DIR),
# BACKUP_UPLOAD_CMD (optional; run as `bash -c "$BACKUP_UPLOAD_CMD" _ <file>` for each new file, e.g.
# 'rclone copy "$1" remote:clyptus-backups' or 'rsync -a "$1" backup@host:/srv/backups/'). Copies kept only
# on the server do not survive losing the server: set BACKUP_UPLOAD_CMD.
# Backups contain user data and chat history: the directory is created 0700 and files 0600.
set -euo pipefail
cd "$(dirname "$0")/../.."

BACKUP_DIR="${BACKUP_DIR:-/opt/clyptus/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-}"
[[ -n "$KEY_FILE" && -r "$KEY_FILE" ]] || { echo "Backup failed: BACKUP_ENCRYPTION_KEY_FILE must point to a readable key outside BACKUP_DIR." >&2; exit 1; }
COMPOSE=(docker compose -f docker-compose.prod.yml)
stamp="$(date +%F-%H%M%S)"
dump="$BACKUP_DIR/sap_brim_ai-$stamp.dump.enc"
docs="$BACKUP_DIR/documents-$stamp.tgz.enc"
generated="$BACKUP_DIR/generated-files-$stamp.tgz.enc"
manifest="$BACKUP_DIR/backup-$stamp.manifest.json"
python3 -c 'import pathlib,sys; k=pathlib.Path(sys.argv[1]).resolve(); d=pathlib.Path(sys.argv[2]).resolve(); sys.exit(1 if k.is_relative_to(d) or len(k.read_bytes().strip()) < 32 else 0)' "$KEY_FILE" "$BACKUP_DIR" \
  || { echo "Backup failed: use a separate key file containing at least 32 bytes." >&2; exit 1; }
tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/clyptus-backup.XXXXXX")"
trap 'rm -rf "$tmpdir"' EXIT

umask 077
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

plain_dump="$tmpdir/sap_brim_ai.dump"
plain_docs="$tmpdir/documents.tgz"
plain_generated="$tmpdir/generated-files.tgz"

"${COMPOSE[@]}" exec -T postgres pg_dump -U sap_brim_ai -d sap_brim_ai -Fc > "$plain_dump"
[[ -s "$plain_dump" ]] || { echo "Backup failed: the dump is empty." >&2; exit 1; }
# A readable table of contents proves the archive is a complete, valid custom-format dump.
"${COMPOSE[@]}" exec -T postgres pg_restore --list < "$plain_dump" > /dev/null \
  || { echo "Backup failed: the dump cannot be read back." >&2; exit 1; }

if [[ -d knowledge_base/documents ]]; then
  tar -czf "$plain_docs" knowledge_base/documents
else
  tar -czf "$plain_docs" -T /dev/null
fi

# Generated files live in a named volume and are streamed from the backend container.
"${COMPOSE[@]}" exec -T backend sh -c 'if [ -d /app/generated_files ]; then tar -czf - -C /app/generated_files .; else tar -czf - -T /dev/null; fi' > "$plain_generated"
tar -tzf "$plain_docs" > /dev/null || { echo "Backup failed: document archive cannot be read back." >&2; exit 1; }
tar -tzf "$plain_generated" > /dev/null || { echo "Backup failed: generated-file archive cannot be read back." >&2; exit 1; }

for pair in \
  "$plain_dump:$dump" \
  "$plain_docs:$docs" \
  "$plain_generated:$generated"; do
  plain="${pair%%:*}"
  encrypted="${pair#*:}"
  openssl enc -aes-256-cbc -pbkdf2 -salt -in "$plain" -out "$encrypted.partial" -pass "file:$KEY_FILE" \
    || { rm -f "$encrypted.partial"; echo "Backup failed: encryption failed for $(basename "$encrypted")." >&2; exit 1; }
  [[ -s "$encrypted.partial" ]] || { rm -f "$encrypted.partial"; echo "Backup failed: encrypted file is empty." >&2; exit 1; }
  mv "$encrypted.partial" "$encrypted"
done

python3 scripts/production/backup_manifest.py sign --key-file "$KEY_FILE" --manifest "$manifest" "$dump" "$docs" "$generated"

if [[ -n "${BACKUP_UPLOAD_CMD:-}" ]]; then
  for file in "$dump" "$docs" "$generated" "$manifest"; do
    bash -c "$BACKUP_UPLOAD_CMD" _ "$file" || { echo "Backup kept locally, but the upload of $file FAILED." >&2; exit 2; }
  done
else
  echo "WARN: BACKUP_UPLOAD_CMD is not set; backups exist only on this server." >&2
fi

find "$BACKUP_DIR" -maxdepth 1 -type f \( -name 'sap_brim_ai-*.dump.enc' -o -name 'documents-*.tgz.enc' -o -name 'generated-files-*.tgz.enc' -o -name 'backup-*.manifest.json' \) -mtime +"$KEEP_DAYS" -delete
echo "Backup written: $dump ($(du -h "$dump" | cut -f1)); older than $KEEP_DAYS days pruned."

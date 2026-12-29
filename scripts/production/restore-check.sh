#!/usr/bin/env bash
# Rehearse a restore: load the newest (or the given) dump into a SCRATCH database next to the live one,
# count what came back, and drop only that scratch database. The live database is never touched.
#   scripts/production/restore-check.sh [path/to/sap_brim_ai-DATE.dump]
# Run it after the first backup and then regularly (e.g. monthly): a backup is only proven by a restore.
set -euo pipefail
cd "$(dirname "$0")/../.."

BACKUP_DIR="${BACKUP_DIR:-/opt/clyptus/backups}"
KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-}"
[[ -n "$KEY_FILE" && -r "$KEY_FILE" ]] || { echo "Restore failed: BACKUP_ENCRYPTION_KEY_FILE must point to a readable key outside BACKUP_DIR." >&2; exit 1; }
dump="${1:-$(ls -1t "$BACKUP_DIR"/sap_brim_ai-*.dump.enc 2>/dev/null | head -n 1)}"
[[ -n "$dump" && -s "$dump" ]] || { echo "No encrypted backup found (looked in $BACKUP_DIR)." >&2; exit 1; }
COMPOSE=(docker compose -f docker-compose.prod.yml)
scratch="restore_check_$(date +%s)"   # the drop below only ever targets a name with this prefix
tmpdir="$(mktemp -d "${TMPDIR:-/tmp}/clyptus-restore.XXXXXX")"
plain_dump="$tmpdir/sap_brim_ai.dump"
stamp="${dump##*sap_brim_ai-}"
stamp="${stamp%.dump.enc}"
docs="$BACKUP_DIR/documents-$stamp.tgz.enc"
generated="$BACKUP_DIR/generated-files-$stamp.tgz.enc"
manifest="$BACKUP_DIR/backup-$stamp.manifest.json"
# Fail closed for old unauthenticated sets. Migrate/validate legacy backups in a
# separate recovery environment; never silently decrypt an unverified archive.
details="$(python3 scripts/production/backup_manifest.py verify --key-file "$KEY_FILE" --manifest "$manifest" "$dump" "$docs" "$generated")"
echo "Backup authenticated: $details"
plain_docs="$tmpdir/documents.tgz"
plain_generated="$tmpdir/generated-files.tgz"

pg() { "${COMPOSE[@]}" exec -T postgres sh -c "$1"; }
cleanup() { pg "dropdb -U \"\$POSTGRES_USER\" --if-exists $scratch" > /dev/null 2>&1 || true; rm -rf "$tmpdir"; }
trap cleanup EXIT

openssl enc -d -aes-256-cbc -pbkdf2 -in "$dump" -out "$plain_dump" -pass "file:$KEY_FILE" \
  || { echo "Restore failed: backup decryption failed." >&2; exit 1; }
for pair in "$docs:$plain_docs" "$generated:$plain_generated"; do
  encrypted="${pair%%:*}"
  plain="${pair#*:}"
  [[ -s "$encrypted" ]] || { echo "Restore failed: matching archive is missing ($(basename "$encrypted"))." >&2; exit 1; }
  openssl enc -d -aes-256-cbc -pbkdf2 -in "$encrypted" -out "$plain" -pass "file:$KEY_FILE" \
    || { echo "Restore failed: archive decryption failed ($(basename "$encrypted"))." >&2; exit 1; }
  tar -tzf "$plain" > /dev/null || { echo "Restore failed: archive integrity check failed ($(basename "$encrypted"))." >&2; exit 1; }
done

pg "createdb -U \"\$POSTGRES_USER\" -O sap_brim_ai $scratch"
# pgvector can only be created by a superuser; the restore below runs as the app role and then skips it.
pg "psql -v ON_ERROR_STOP=1 -U \"\$POSTGRES_USER\" -d $scratch -c 'CREATE EXTENSION IF NOT EXISTS vector'"
"${COMPOSE[@]}" exec -T postgres sh -c "pg_restore -U \"\$POSTGRES_USER\" -d $scratch --no-owner --role=sap_brim_ai --no-comments --exit-on-error" < "$plain_dump"

tables=$(pg "psql -U \"\$POSTGRES_USER\" -d $scratch -Atc \"select count(*) from information_schema.tables where table_schema='public'\"")
users=$(pg "psql -U \"\$POSTGRES_USER\" -d $scratch -Atc \"select count(*) from users\"" 2>/dev/null || echo "n/a")
revision=$(pg "psql -U \"\$POSTGRES_USER\" -d $scratch -Atc \"select string_agg(version_num, ',' order by version_num) from alembic_version\"" 2>/dev/null || echo "none")
expected="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1]).get("schema_revision", ""))' "$details")"
[[ -z "$expected" || "$expected" == "$revision" ]] \
  || { echo "Restore failed: the restored schema is $revision, the backup was signed as $expected." >&2; exit 1; }
echo "Restored schema revision: $revision."
echo "Restore rehearsal OK: $(basename "$dump") -> $tables tables, $users users, documents and generated files verified in scratch database $scratch (now dropped)."

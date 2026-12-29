#!/usr/bin/env bash
# MINIMUM backup: PostgreSQL dump + a copy of the secrets file (.env), in one dated folder.
#
#   scripts/backup.sh                    # database + .env
#   scripts/backup.sh --with-documents   # also archive knowledge_base/documents
#
# Settings (environment): BACKUP_DIR (default /opt/clyptus/backups), BACKUP_KEEP_DAYS (default 14).
# Output: $BACKUP_DIR/minimal-<UTC timestamp>/ with
#   sap_brim_ai.dump        pg_dump custom format of the application database (verified: read back completely)
#   env.backup              copy of the settings file, $APP_ENV_FILE or .env (SECRETS IN PLAIN TEXT: 0700/0600)
#   alembic_revision.txt    database migration revision at backup time (needed for a restore/rollback)
#   image_tag.txt           application image tag that was running
#   before_release.txt      only when made by scripts/deploy.sh: the release that was about to be installed
#   documents.tgz           only with --with-documents
#   SHA256SUMS
#
# LIMITS (accepted risk OPS-02, ACCEPTED_RISKS.md): the copy stays on THIS server and is not encrypted.
# Copy each folder off the server (RUNBOOK.md, "Backup"). scripts/production/backup.sh is the encrypted,
# off-host-capable variant.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/production/common.sh
. scripts/production/common.sh

with_documents=0
for arg in "$@"; do
  case "$arg" in
    --with-documents) with_documents=1 ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 64 ;;
  esac
done

BACKUP_DIR="${BACKUP_DIR:-/opt/clyptus/backups}"
KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
# The settings file the containers use (docker-compose.prod.yml: env_file ${APP_ENV_FILE:-.env}).
ENV_FILE="${APP_ENV_FILE:-.env}"

[[ -f "$ENV_FILE" ]] || { echo "Backup failed: $ENV_FILE not found in $(pwd)." >&2; exit 1; }
[[ "$KEEP_DAYS" =~ ^[0-9]+$ && "$KEEP_DAYS" -ge 1 ]] || { echo "Backup failed: BACKUP_KEEP_DAYS must be a whole number >= 1." >&2; exit 1; }
grep -qx postgres <<<"$("${COMPOSE[@]}" ps --status running --services 2>/dev/null)" \
  || { echo "Backup failed: the postgres container is not running (docker compose ps)." >&2; exit 1; }

umask 077
mkdir -p .deploy "$BACKUP_DIR"
chmod 700 .deploy "$BACKUP_DIR"
# One backup at a time (a cron run and a deployment can otherwise overlap).
exec 8>.deploy/backup.lock
flock -w 900 8 || { echo "Backup failed: another backup is still running after 15 minutes." >&2; exit 1; }

stamp="$(date -u +%Y%m%dT%H%M%S%3NZ)$$"  # the process id keeps names unique when two backups start together
final="$BACKUP_DIR/minimal-$stamp"
work="$final.partial"
trap 'rm -rf "$work"' EXIT
mkdir "$work"

echo "Dumping database sap_brim_ai..."
"${COMPOSE[@]}" exec -T postgres pg_dump -U sap_brim_ai -d sap_brim_ai -Fc > "$work/sap_brim_ai.dump"
verify_dump "$work/sap_brim_ai.dump"

db_revision > "$work/alembic_revision.txt" || { echo "Backup failed: the schema revision cannot be read." >&2; exit 1; }
running_release > "$work/image_tag.txt"
[[ -z "${BACKUP_FOR_RELEASE:-}" ]] || printf '%s\n' "$BACKUP_FOR_RELEASE" > "$work/before_release.txt"

cp "$ENV_FILE" "$work/env.backup"

if (( with_documents )); then
  echo "Archiving knowledge_base/documents..."
  if [[ -d knowledge_base/documents ]]; then tar -czf "$work/documents.tgz" knowledge_base/documents; else tar -czf "$work/documents.tgz" -T /dev/null; fi
  tar -tzf "$work/documents.tgz" > /dev/null || { echo "Backup failed: document archive cannot be read back." >&2; exit 1; }
fi

(cd "$work" && sha256sum -- * > SHA256SUMS)
chmod 600 "$work"/*
mv -T "$work" "$final"
trap - EXIT

# Left behind by a killed run (they hold secrets). The lock proves that no backup is using them.
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name 'minimal-*.partial' -exec rm -rf -- {} +
# The backup is complete: a clean-up problem must not turn it into a failure.
state expire-backups "$BACKUP_DIR" "$KEEP_DAYS" || echo "WARN: expired backups were not removed." >&2
[[ -z "${BACKUP_RESULT_FILE:-}" ]] || printf '%s\n' "$final" > "$BACKUP_RESULT_FILE"

echo "Backup written: $final ($(du -sh "$final" | cut -f1)); migration revision $(cat "$final/alembic_revision.txt")."
echo "WARNING: this copy is on the same server and contains secrets in plain text. Copy it off the server."

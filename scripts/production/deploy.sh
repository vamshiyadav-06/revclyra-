#!/usr/bin/env bash
# scripts/deploy.sh for the commit that is checked out now, with the encrypted backup (scripts/production/backup.sh, which
# needs BACKUP_ENCRYPTION_KEY_FILE). There is one deployment procedure; every option and exit status is described there.
#   scripts/production/deploy.sh
set -euo pipefail
exec bash "$(dirname "$0")/../deploy.sh" --no-pull --backup encrypted "$@"

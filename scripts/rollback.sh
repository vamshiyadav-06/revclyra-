#!/usr/bin/env bash
# Start an earlier release again, if the database schema allows it. Never migrates, downgrades or restores a database.
#
#   scripts/rollback.sh                 # back to the release before the current one
#   scripts/rollback.sh --to <tag>      # back to a specific release (docker image ls sap-brim-backend)
#
# scripts/deploy.sh calls it with --from-deploy when a new release fails its health or smoke checks.
# Exit status: 0 restored and verified; 21 refused, nothing changed (manual action needed); 22 started but not
# verified; 64 usage; 75 another deployment is running.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/production/common.sh
. scripts/production/common.sh

target='' from_deploy=0
while (( $# )); do
  case "$1" in
    --to) target="${2:-}"; [[ -n "$target" ]] || { echo "--to needs a release tag." >&2; exit 64; }; shift 2 ;;
    --from-deploy) from_deploy=1; shift ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 64 ;;
  esac
done

mkdir -p .deploy
chmod 700 .deploy
# deploy.sh passes its own lock on as descriptor 9; a manual run takes the same lock.
(( from_deploy )) || exec 9>.deploy/production-deploy.lock
flock -n 9 || { echo "Another deployment is already running." >&2; exit 75; }

refuse() {
  printf 'ROLLBACK REFUSED: %s\nNothing was changed by the rollback.\n' "$1" >&2
  exit 21
}

current="$(cat .deploy/production-image-tag 2>/dev/null || true)"
if [[ -z "$target" ]]; then
  # A failed deployment never became the current release, so the current one is the one to restore.
  if (( from_deploy )); then target="$current"; else target="$(state get "${current:-none}" previous_release)"; fi
fi
[[ -n "$target" ]] || refuse "no earlier successful release is recorded."

step "Check that release $target can run"
for service in backend web; do
  id="$(docker image inspect --format '{{.Id}}' "sap-brim-$service:$target" 2>/dev/null)" \
    || refuse "image sap-brim-$service:$target is not on this server."
  recorded="$(state get "$target" "image_$service")"
  [[ -z "$recorded" || "$recorded" == "$id" ]] \
    || refuse "image sap-brim-$service:$target is not the image that was deployed (the tag was overwritten)."
done
schema="$(db_revision)" || refuse "the database schema revision cannot be read."
needed="$(image_schema_head "$target")" || refuse "the schema revision of release $target cannot be read from its image."
if [[ "$schema" != "$needed" ]]; then
  echo "Database schema: $schema. Release $target needs: $needed." >&2
  recovery_options
  refuse "release $target cannot start on this database schema."
fi
echo "Schema $schema matches."

step "Start release $target"
export IMAGE_TAG="$target"
# The Compose file that release was deployed with, when recorded: networks and settings belong to the release.
if [[ -f ".deploy/releases/$target.compose.yml" ]]; then
  COMPOSE=(docker compose --project-directory . -f ".deploy/releases/$target.compose.yml")
  [[ ! -f ".deploy/releases/$target.nginx.yml" ]] || COMPOSE+=(-f ".deploy/releases/$target.nginx.yml")
fi
services=("${APP_SERVICES[@]}")
docker image inspect "sap-brim-egress-proxy:$target" > /dev/null 2>&1 && services=(egress-proxy "${services[@]}")

unverified() {
  echo "ROLLBACK NOT VERIFIED: release $target was started but $1. Manual action is needed (RUNBOOK.md, section 8)." >&2
  exit 22
}
"${COMPOSE[@]}" up -d --no-deps --no-build "${services[@]}" || unverified "its containers did not all start"
wait_healthy "$target" || unverified "is not healthy"
wait_smoke "${DEPLOY_SMOKE_ATTEMPTS:-12}" || unverified "the smoke test fails"

if [[ "$target" != "$current" ]]; then
  [[ -z "$(state get "${current:-none}" release)" ]] || state set "$current" "rolled_back_to=$target"
  state publish "$target"
fi
echo
echo "ROLLBACK SUCCEEDED: $target is running and verified (sign-in was not tested)."

#!/usr/bin/env bash
# Deploy or update the production stack on this server: source -> build -> preflight -> back up -> migrate -> start ->
# health -> smoke test. The one deployment entrypoint, for operators and for CI. Never asks a question.
#
#   scripts/deploy.sh                       # pull the current branch, then deploy it
#   scripts/deploy.sh --no-pull             # deploy exactly the commit that is checked out now
#   scripts/deploy.sh --commit <full sha>   # deploy exactly this commit (fetched if missing, checked out detached)
#   scripts/deploy.sh --backup encrypted    # back up with scripts/production/backup.sh (default: plain, scripts/backup.sh)
#
# Exit status:
#    0  deployed and verified
#    1  failed before the application was replaced; the running release was not touched
#   20  the new release failed; the previous release was restored and verified
#   21  manual action needed: the database was migrated, or there is no earlier release to restore
#   22  the new release failed, and so did restoring the previous one
#   64  wrong usage      75  another deployment is running
#
# Safety:
# - Refuses to run with an invalid .env or uncommitted source changes (scripts/production/release_id.py).
# - A release is recorded as deployed (.deploy/production-image-tag) only after every check has passed.
# - After a migration nothing is rolled back automatically: the previous release cannot start on the new schema.
# - Never runs `down -v`, never deletes a volume, never downgrades or restores a database.
set -euo pipefail
cd "$(dirname "$0")/.."

# Everything is in functions: Bash reads a script while running it, and the pull below may replace this file.
stage=''
begun=0
signalled=0
migrating=0
app_replaced=0
proxy_replaced=0
schema_before=''

restore_proxy() {  # the proxy is replaced before the preflight, so a deployment that stops later must put it back
  local previous
  previous="$(cat .deploy/production-image-tag 2>/dev/null)"
  (( proxy_replaced )) && [[ -n "$previous" ]] || return 0
  docker image inspect "sap-brim-egress-proxy:$previous" > /dev/null 2>&1 || return 0
  IMAGE_TAG="$previous" "${COMPOSE[@]}" up -d --no-deps --no-build egress-proxy > /dev/null 2>&1 \
    || echo "WARN: the egress proxy of release $previous could not be restarted." >&2
}

on_exit() {
  local code=$? status=failed rollback=not_needed schema_now result=1 log
  trap - EXIT
  trap '' INT TERM HUP PIPE  # the clean-up must finish, also when the terminal or the CI agent is gone
  set +e
  (( begun )) || exit "$code"
  (( signalled )) && status=interrupted
  echo >&2
  echo "DEPLOYMENT FAILED at step '$stage' (exit $code): $IMAGE_TAG" >&2
  # A running migration rolls back when its client goes away, but it may also have been committed: ask the database.
  schema_now="$(db_revision 2>/dev/null)" || schema_now=unknown
  if (( app_replaced )); then
    # Application logs can hold user data: keep them out of the console and CI output.
    log=".deploy/releases/$IMAGE_TAG.log"
    (umask 077; { "${COMPOSE[@]}" ps -a; "${COMPOSE[@]}" logs --tail=200 "${APP_SERVICES[@]}"; } > "$log" 2>&1)
    echo "Container states and logs: $log" >&2
  fi
  if [[ -z "$previous" ]] && (( migrating )); then
    rollback=refused; result=21
    echo "First deployment: there is no earlier release to restore. Fix the cause and deploy again." >&2
  elif (( migrating )) && [[ "$schema_now" != "$schema_before" ]]; then
    rollback=refused; result=21
    echo "Database schema before: $schema_before; now: $schema_now. Release $previous was not started again." >&2
    recovery_options
  elif (( app_replaced )); then
    bash scripts/rollback.sh --from-deploy
    case $? in
      0) rollback=restored; result=20 ;;
      21) rollback=refused; result=21 ;;
      *) rollback=failed; result=22 ;;
    esac
  else
    restore_proxy
    echo "The running release (${previous:-none}) was not replaced and the database schema is unchanged." >&2
  fi
  state finish "$IMAGE_TAG" "status=$status" "failed_step=$stage" "rollback=$rollback" "schema_after=$schema_now" "exit_code=$result" \
    || echo "WARN: the release record could not be written." >&2
  echo "DEPLOYMENT FAILED: $IMAGE_TAG (exit $result). Next steps: RUNBOOK.md, section 9." >&2
  exit "$result"
}

enter() { stage="$1"; step "$2"; (( ! begun )) || state set "$IMAGE_TAG" "step=$1"; }

main() {
  local pull=1 commit='' backup_kind="${DEPLOY_BACKUP:-plain}" head attempts result backup
  local arguments=("$@")
  while (( $# )); do
    case "$1" in
      --no-pull) pull=0; shift ;;
      --commit) commit="${2:-}"; [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || { echo "--commit needs a full 40-character commit id." >&2; exit 64; }; shift 2 ;;
      --backup) backup_kind="${2:-}"; shift; (( ! $# )) || shift ;;
      -h|--help) sed -n '2,23p' "$0"; exit 0 ;;
      *) echo "Unknown option: $1" >&2; exit 64 ;;
    esac
  done
  [[ "$backup_kind" == plain || "$backup_kind" == encrypted ]] || { echo "--backup must be plain or encrypted." >&2; exit 64; }

  [[ -f .env ]] || { echo "Missing .env; start with: cp .env.production.example .env" >&2; exit 1; }
  [[ "$(stat -c %a .env)" == "600" ]] || { echo "Refusing: .env must have permissions 600 (chmod 600 .env)." >&2; exit 1; }
  command -v flock >/dev/null || { echo "Deployment requires flock (util-linux)." >&2; exit 1; }
  mkdir -p .deploy
  chmod 700 .deploy
  exec 9>.deploy/production-deploy.lock
  flock -n 9 || { echo "Another deployment is already running." >&2; exit 75; }

  printf '\n==> 1/10 Source\n'
  head="$(git rev-parse HEAD)"
  if [[ -n "$commit" ]]; then
    git cat-file -e "$commit^{commit}" 2>/dev/null || git fetch --quiet origin || exit 1
    [[ "$head" == "$commit" ]] || git checkout --quiet --detach "$commit" || exit 1
  elif (( pull )); then
    git pull --ff-only || exit 1
  fi
  if [[ "$(git rev-parse HEAD)" != "$head" ]]; then
    # Continue with the scripts of the commit being deployed. It is checked out now, so the next pass changes nothing.
    [[ -n "$commit" ]] || arguments+=(--no-pull)
    exec bash scripts/deploy.sh "${arguments[@]}"
  fi
  echo "Deploying commit $head."
  # shellcheck source=scripts/production/common.sh
  . scripts/production/common.sh

  enter validate "2/10 Validate .env"
  python3 scripts/production/validate_env.py .env

  enter release "3/10 Create release tag (requires a clean, committed source tree)"
  IMAGE_TAG="$(python3 scripts/production/release_id.py)"
  export IMAGE_TAG
  previous="$(cat .deploy/production-image-tag 2>/dev/null || true)"
  trap on_exit EXIT
  trap 'signalled=1; exit 130' INT
  trap 'signalled=1; exit 143' TERM
  trap 'signalled=1; exit 129' HUP
  trap 'signalled=1; exit 141' PIPE
  state begin "$IMAGE_TAG" "$head"
  begun=1
  echo "New release: $IMAGE_TAG (previous: ${previous:-none})"

  enter build "4/10 Build images (first build: 10-20 minutes)"
  "${COMPOSE[@]}" config --quiet
  "${COMPOSE[@]}" build
  cp docker-compose.prod.yml ".deploy/releases/$IMAGE_TAG.compose.yml"  # what a later rollback starts this release with
  if nginx_mode; then cp docker-compose.nginx.yml ".deploy/releases/$IMAGE_TAG.nginx.yml"; fi
  state set "$IMAGE_TAG" "image_backend=$(docker image inspect --format '{{.Id}}' "sap-brim-backend:$IMAGE_TAG")" \
    "image_web=$(docker image inspect --format '{{.Id}}' "sap-brim-web:$IMAGE_TAG")"

  enter infrastructure "5/10 Start database, Redis and egress proxy"
  # --no-recreate: never replace running stateful containers as a side effect of an application release.
  "${COMPOSE[@]}" up -d --no-recreate postgres redis
  proxy_replaced=1
  "${COMPOSE[@]}" up -d --no-deps --no-build egress-proxy
  local healthy=0
  for _ in $(seq 1 60); do
    if [[ "$("${COMPOSE[@]}" ps --format '{{.Health}}' postgres redis egress-proxy | grep -c '^healthy$')" == "3" ]]; then
      healthy=1; break
    fi
    sleep 2
  done
  (( healthy )) || { echo "postgres, redis or egress-proxy did not become healthy." >&2; "${COMPOSE[@]}" ps >&2; exit 1; }

  enter preflight "6/10 Preflight inside the new backend image (settings, database, parser sandbox, AI providers)"
  "${COMPOSE[@]}" run --rm --no-deps backend python -m backend.app.preflight --expect-production --check-db --check-parser --check-providers
  schema_before="$(db_revision)" || { echo "The database schema revision cannot be read." >&2; exit 1; }
  local schema_target
  schema_target="$(image_schema_head "$IMAGE_TAG")" || { echo "The schema revision of the new image cannot be read." >&2; exit 1; }
  state set "$IMAGE_TAG" "schema_before=$schema_before" "schema_target=$schema_target"
  if [[ "$schema_before" == "$schema_target" ]]; then
    echo "Schema: $schema_before, no migration."
  else
    echo "Schema: $schema_before -> $schema_target. AFTER THIS MIGRATION RELEASE ${previous:-none} CANNOT BE STARTED AGAIN."
  fi

  enter backup "7/10 Back up BEFORE migrating ($backup_kind)"
  local backup_at
  backup_at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"  # before the dump starts: later writes may be missing from it
  export BACKUP_FOR_RELEASE="$IMAGE_TAG" BACKUP_RESULT_FILE=".deploy/releases/$IMAGE_TAG.backup"
  if [[ "$backup_kind" == plain ]]; then
    bash scripts/backup.sh
  elif [[ "$schema_before" == empty ]]; then
    echo "The database has no tables yet: nothing to back up."
  else
    result=0
    bash scripts/production/backup.sh || result=$?
    # 2 = the verified copy exists on this server, but the off-server upload failed.
    (( result == 0 || result == 2 )) || exit 1
    (( result == 0 )) || echo "WARN: backup upload failed (kept locally)." >&2
  fi
  if [[ -f "$BACKUP_RESULT_FILE" ]]; then
    backup="$(cat "$BACKUP_RESULT_FILE")"
    rm -f "$BACKUP_RESULT_FILE"
    state set "$IMAGE_TAG" "backup=$backup" "backup_at=$backup_at"
  elif [[ "$schema_before" != empty ]]; then
    echo "The backup script did not report a verified backup." >&2; exit 1
  fi

  enter migrate "8/10 Migrate database (alembic upgrade head)"
  migrating=1
  "${COMPOSE[@]}" run --rm --no-deps backend python -m alembic -c backend/alembic.ini upgrade head
  local schema_after
  schema_after="$(db_revision)" || { echo "The database schema revision cannot be read." >&2; exit 1; }
  [[ "$schema_after" == "$schema_target" ]] || { echo "The database is at $schema_after, expected $schema_target." >&2; exit 1; }

  enter start "9/10 Start application containers and wait until all are healthy"
  app_replaced=1
  "${COMPOSE[@]}" up -d --no-deps --no-build "${APP_SERVICES[@]}"
  stage=health
  wait_healthy "$IMAGE_TAG"

  enter smoke "10/10 Smoke test"
  # The first certificate can take minutes; later deployments keep it.
  if [[ -n "$previous" ]]; then attempts=12; else attempts=36; fi
  wait_smoke "${DEPLOY_SMOKE_ATTEMPTS:-$attempts}"
  if [[ -n "${SMOKE_EMAIL:-}" && -n "${SMOKE_PASSWORD:-}" ]]; then bash scripts/smoke_test.sh; fi

  enter record "Record the release"
  trap '' INT TERM HUP PIPE  # verified: from here on an interruption must not undo it
  state publish "$IMAGE_TAG"
  trap - EXIT
  state finish "$IMAGE_TAG" status=succeeded rollback=not_needed "schema_after=$schema_after" exit_code=0 \
    || echo "WARN: the release record could not be completed; the release itself is recorded." >&2
  echo
  echo "DEPLOYMENT SUCCEEDED: $IMAGE_TAG"
  [[ -z "$previous" ]] || echo "Previous release: $previous (go back with: bash scripts/rollback.sh)"
  exit 0
}

main "$@"

#!/usr/bin/env bash
# Deploy or update the production stack on this server: pull -> build -> back up -> migrate -> start -> smoke test.
#
#   scripts/deploy.sh               # normal run (pulls the current branch first)
#   scripts/deploy.sh --no-pull     # deploy exactly the commit that is checked out now
#
# Safety:
# - Refuses to run with an invalid .env or uncommitted source changes (scripts/production/release_id.py).
# - Takes a database + .env backup (scripts/backup.sh) BEFORE migrating. ROLLBACK AFTER A SCHEMA CHANGE DOES NOT
#   WORK by switching images (accepted risk OPS-01): the way back is restoring that backup (RUNBOOK.md).
# - Never runs `down -v` and never deletes a volume.
# - Shares its lock and release record (.deploy/) with scripts/production/deploy.sh, so the two never overlap.
set -euo pipefail
cd "$(dirname "$0")/.."

pull=1
for arg in "$@"; do
  case "$arg" in
    --no-pull) pull=0 ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "Unknown option: $arg" >&2; exit 64 ;;
  esac
done

COMPOSE=(docker compose -f docker-compose.prod.yml)
step() { printf '\n==> %s\n' "$*"; }

[[ -f .env ]] || { echo "Missing .env; start with: cp .env.production.example .env" >&2; exit 1; }
[[ "$(stat -c %a .env)" == "600" ]] || { echo "Refusing: .env must have permissions 600 (chmod 600 .env)." >&2; exit 1; }
command -v flock >/dev/null || { echo "Deployment requires flock (util-linux)." >&2; exit 1; }
mkdir -p .deploy
chmod 700 .deploy
exec 9>.deploy/production-deploy.lock
flock -n 9 || { echo "Another deployment is already running." >&2; exit 1; }

step "1/9 Pull source"
if (( pull )); then
  git pull --ff-only
else
  echo "Skipped (--no-pull). Deploying $(git rev-parse --short HEAD)."
fi

step "2/9 Validate .env"
python3 scripts/production/validate_env.py .env

step "3/9 Create release tag (requires a clean, committed source tree)"
export IMAGE_TAG
IMAGE_TAG="$(python3 scripts/production/release_id.py)"
previous=''
[[ -f .deploy/production-image-tag ]] && previous="$(cat .deploy/production-image-tag)"
echo "New release: $IMAGE_TAG (previous: ${previous:-none})"

step "4/9 Build images (first build: 10-20 minutes)"
"${COMPOSE[@]}" config --quiet
"${COMPOSE[@]}" build

step "5/9 Start database, Redis and egress proxy"
# --no-recreate: never replace running stateful containers as a side effect of an application release.
"${COMPOSE[@]}" up -d --no-recreate postgres redis
"${COMPOSE[@]}" up -d --no-deps --no-build egress-proxy
healthy=0
for _ in $(seq 1 60); do
  if [[ "$("${COMPOSE[@]}" ps --format '{{.Health}}' postgres redis egress-proxy | grep -c '^healthy$')" == "3" ]]; then
    healthy=1; break
  fi
  sleep 2
done
(( healthy )) || { echo "postgres, redis or egress-proxy did not become healthy." >&2; "${COMPOSE[@]}" ps >&2; exit 1; }

step "6/9 Preflight inside the new backend image (settings, database, parser sandbox, AI providers)"
"${COMPOSE[@]}" run --rm --no-deps backend python -m backend.app.preflight --expect-production --check-db --check-parser --check-providers

step "7/9 Back up database and .env BEFORE migrating"
bash scripts/backup.sh

step "8/9 Migrate database (alembic upgrade head)"
"${COMPOSE[@]}" run --rm --no-deps backend python -m alembic -c backend/alembic.ini upgrade head

step "9/9 Start application containers"
"${COMPOSE[@]}" up -d --no-deps --no-build backend ingest-worker web

echo "Waiting for the backend health check (up to 5 minutes)..."
for _ in $(seq 1 60); do
  if "${COMPOSE[@]}" exec -T backend python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4).status == 200 else 1)" >/dev/null 2>&1; then
    printf '%s\n' "$IMAGE_TAG" > .deploy/production-image-tag
    chmod 600 .deploy/production-image-tag
    echo "Backend healthy. Release $IMAGE_TAG recorded."
    step "Smoke test"
    if bash scripts/smoke_test.sh; then
      echo
      echo "DEPLOYMENT SUCCEEDED: $IMAGE_TAG"
      exit 0
    fi
    echo
    echo "DEPLOYMENT FINISHED BUT THE SMOKE TEST FAILED. See RUNBOOK.md, 'If the deployment fails'." >&2
    exit 1
  fi
  sleep 5
done

echo "DEPLOYMENT FAILED: the backend did not become healthy. The stack was left running for inspection." >&2
"${COMPOSE[@]}" ps >&2
"${COMPOSE[@]}" logs --tail=100 backend >&2
echo "Next steps: RUNBOOK.md, 'If the deployment fails'. The pre-migration backup is the newest folder in" >&2
echo "${BACKUP_DIR:-/opt/clyptus/backups}/minimal-*. Previous release: ${previous:-none}." >&2
exit 1
